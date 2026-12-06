"""Account flows without allauth (OPERATIONS.md §3.16).

Every answer that could reveal whether an email has an account is identical
for both cases (register, resend, password reset).
"""

from __future__ import annotations

from typing import Any

from django.contrib.auth import get_user_model
from django.contrib.auth.hashers import make_password
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import IntegrityError, transaction
from drf_spectacular.utils import extend_schema
from rest_framework import permissions, response, serializers, status
from rest_framework.request import Request
from rest_framework.views import APIView

from apps.accounts import emails
from apps.accounts.email_tokens import (
    confirmation_token_is_valid,
    parse_key,
    token_is_valid,
)
from apps.accounts.serializers import (
    ConfirmSerializer,
    DetailSerializer,
    EmailSerializer,
    RegisterSerializer,
    ResetConfirmSerializer,
)
from apps.accounts.services import deactivate_account
from apps.accounts.throttles import (
    DeactivateRateThrottle,
    EmailRateThrottle,
    RegisterRateThrottle,
)
from apps.accounts.turnstile import remote_ip, turnstile_enabled, verify_turnstile_token
from apps.api_auth.serializers import ErrorSerializer

User = get_user_model()


def _ok(detail: str, code: int = status.HTTP_200_OK) -> response.Response:
    return response.Response({"detail": detail}, status=code)


def _captcha_refused(
    request: Request, data: dict[str, Any]
) -> response.Response | None:
    """400 `captcha_failed` when Turnstile is on and the token does not verify."""
    token = data.pop("turnstile_token", "")
    if turnstile_enabled() and not verify_turnstile_token(token, remote_ip(request)):
        return response.Response(
            {"code": "captcha_failed", "detail": "The anti-robot check failed."},
            status=status.HTTP_400_BAD_REQUEST,
        )
    return None


def _invalid_key() -> response.Response:
    return response.Response(
        {"code": "invalid_key", "detail": "This link is invalid or has expired."},
        status=status.HTTP_400_BAD_REQUEST,
    )


class _Anonymous(APIView):
    permission_classes = [permissions.AllowAny]
    authentication_classes: list[type[Any]] = []
    throttle_classes = [EmailRateThrottle]


class RegisterView(_Anonymous):
    throttle_classes = [RegisterRateThrottle]

    @extend_schema(
        operation_id="auth_register",
        request=RegisterSerializer,
        responses={201: DetailSerializer},
    )
    def post(self, request: Request) -> response.Response:
        serializer = RegisterSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = dict(serializer.validated_data)
        if (refused := _captcha_refused(request, data)) is not None:
            return refused
        # Always hash: the response time must not depend on the email.
        hashed = make_password(data.pop("password"))
        user = User.objects.filter(email=data["email"]).first()
        if user is None:
            try:
                with transaction.atomic():
                    user = User.objects.create_user(**data)
                    user.password = hashed
                    user.save(update_fields=["password"])
            except IntegrityError:  # concurrent registration of the same email
                user = None
        elif not user.email_confirmed:
            # Nobody proved this mailbox yet: the latest registration wins, so a
            # squatter's password never survives the owner's own sign-up.
            for name, value in data.items():
                setattr(user, name, value)
            user.password = hashed
            user.save()
        else:
            user = None  # confirmed account: say nothing, send nothing
        if user is not None:
            emails.send_confirmation(user)
        return _ok(
            "Check your mailbox to confirm your address.", status.HTTP_201_CREATED
        )


class ConfirmEmailView(_Anonymous):
    @extend_schema(
        operation_id="auth_confirm",
        request=ConfirmSerializer,
        responses={200: DetailSerializer, 400: ErrorSerializer},
    )
    def post(self, request: Request) -> response.Response:
        serializer = ConfirmSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        parsed = parse_key(serializer.validated_data["key"])
        if parsed is None or not confirmation_token_is_valid(*parsed):
            return _invalid_key()
        user = parsed[0]
        # The account's password is required too: confirming an address that
        # someone else registered must not hand them the account.
        if not user.check_password(serializer.validated_data["password"]):
            return _invalid_key()
        user.email_confirmed = True
        user.save(update_fields=["email_confirmed"])
        return _ok("Email confirmed.")


class ResendConfirmationView(_Anonymous):
    @extend_schema(
        operation_id="auth_resend",
        request=EmailSerializer,
        responses={200: DetailSerializer},
    )
    def post(self, request: Request) -> response.Response:
        serializer = EmailSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        if (
            refused := _captcha_refused(request, dict(serializer.validated_data))
        ) is not None:
            return refused
        email = serializer.validated_data["email"].strip().lower()
        user = User.objects.filter(
            email=email, email_confirmed=False, is_active=True
        ).first()
        if user is not None:
            emails.send_confirmation(user)
        return _ok("If an unconfirmed account exists, a new link was sent.")


class PasswordResetView(_Anonymous):
    @extend_schema(
        operation_id="auth_password_reset",
        request=EmailSerializer,
        responses={200: DetailSerializer},
    )
    def post(self, request: Request) -> response.Response:
        serializer = EmailSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        if (
            refused := _captcha_refused(request, dict(serializer.validated_data))
        ) is not None:
            return refused
        email = serializer.validated_data["email"].strip().lower()
        user = User.objects.filter(email=email, is_active=True).first()
        if user is not None:
            emails.send_password_reset(user)
        return _ok("If an account exists, a reset link was sent.")


class PasswordResetConfirmView(_Anonymous):
    @extend_schema(
        operation_id="auth_password_reset_confirm",
        request=ResetConfirmSerializer,
        responses={200: DetailSerializer, 400: ErrorSerializer},
    )
    def post(self, request: Request) -> response.Response:
        serializer = ResetConfirmSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        parsed = parse_key(serializer.validated_data["key"])
        if parsed is None or not token_is_valid(*parsed):
            return _invalid_key()
        user = parsed[0]
        new_password = serializer.validated_data["new_password"]
        try:
            validate_password(new_password, user=user)
        except DjangoValidationError as exc:
            return response.Response(
                {"code": "invalid_password", "detail": " ".join(exc.messages)},
                status=status.HTTP_400_BAD_REQUEST,
            )
        user.set_password(new_password)
        # The link proves control of the mailbox: it also confirms the address.
        user.email_confirmed = True
        # The pre_save receiver (api_auth.sessions) revokes every refresh token.
        user.save(update_fields=["password", "email_confirmed"])
        return _ok("Password changed.")


class DeactivateSerializer(serializers.Serializer[dict[str, Any]]):
    current_password = serializers.CharField(max_length=128, trim_whitespace=False)


class DeactivateView(APIView):
    """The signed-in account deactivates itself (email and name are kept)."""

    throttle_classes = [DeactivateRateThrottle]

    @extend_schema(
        operation_id="auth_me_deactivate",
        request=DeactivateSerializer,
        responses={204: None, 400: ErrorSerializer},
    )
    def post(self, request: Request) -> response.Response:
        serializer = DeactivateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        deactivate_account(request.user, serializer.validated_data["current_password"])
        return response.Response(status=status.HTTP_204_NO_CONTENT)

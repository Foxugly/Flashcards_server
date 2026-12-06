"""Account flows without allauth (OPERATIONS.md §3.16).

Every answer that could reveal whether an email has an account is identical
for both cases (register, resend, password reset).
"""

from __future__ import annotations

from typing import Any

from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import IntegrityError, transaction
from drf_spectacular.utils import extend_schema
from rest_framework import permissions, response, status
from rest_framework.request import Request
from rest_framework.views import APIView

from apps.accounts import emails
from apps.accounts.email_tokens import (
    confirmation_token_is_valid,
    parse_key,
    token_is_valid,
)
from apps.accounts.serializers import (
    DetailSerializer,
    EmailSerializer,
    KeySerializer,
    RegisterSerializer,
    ResetConfirmSerializer,
)
from apps.accounts.throttles import EmailRateThrottle, RegisterRateThrottle
from apps.api_auth.serializers import ErrorSerializer

User = get_user_model()


def _ok(detail: str, code: int = status.HTTP_200_OK) -> response.Response:
    return response.Response({"detail": detail}, status=code)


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
        if not User.objects.filter(email=data["email"]).exists():
            try:
                with transaction.atomic():
                    user = User.objects.create_user(**data)
            except IntegrityError:  # concurrent registration of the same email
                user = None
            if user is not None:
                emails.send_confirmation(user)
        return _ok(
            "Check your mailbox to confirm your address.", status.HTTP_201_CREATED
        )


class ConfirmEmailView(_Anonymous):
    @extend_schema(
        operation_id="auth_confirm",
        request=KeySerializer,
        responses={200: DetailSerializer, 400: ErrorSerializer},
    )
    def post(self, request: Request) -> response.Response:
        serializer = KeySerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        parsed = parse_key(serializer.validated_data["key"])
        if parsed is None or not confirmation_token_is_valid(*parsed):
            return _invalid_key()
        user = parsed[0]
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

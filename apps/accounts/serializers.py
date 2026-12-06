from __future__ import annotations

from typing import Any

from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError as DjangoValidationError
from rest_framework import serializers
from rest_framework.exceptions import APIException

from apps.accounts.models import UI_LANGUAGES


class InvalidPassword(APIException):
    status_code = 400
    default_code = "invalid_password"
    default_detail = "This password is not accepted."


class RegisterSerializer(serializers.Serializer[dict[str, Any]]):
    email = serializers.EmailField(max_length=254)
    password = serializers.CharField(
        max_length=128, trim_whitespace=False, write_only=True
    )
    first_name = serializers.CharField(max_length=150, required=False, allow_blank=True)
    last_name = serializers.CharField(max_length=150, required=False, allow_blank=True)
    ui_language = serializers.ChoiceField(
        choices=UI_LANGUAGES, required=False, default="fr"
    )
    turnstile_token = serializers.CharField(
        max_length=4096, required=False, allow_blank=True, write_only=True
    )

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        attrs["email"] = attrs["email"].strip().lower()
        candidate = get_user_model()(
            email=attrs["email"],
            first_name=attrs.get("first_name", ""),
            last_name=attrs.get("last_name", ""),
        )
        try:
            validate_password(attrs["password"], user=candidate)
        except DjangoValidationError as exc:
            # A coded error, not non_field_errors: the SPA maps the code to the rules.
            raise InvalidPassword(" ".join(exc.messages)) from exc
        return attrs


class KeySerializer(serializers.Serializer[dict[str, Any]]):
    key = serializers.CharField(max_length=256)


class ConfirmSerializer(KeySerializer):
    password = serializers.CharField(
        max_length=128, trim_whitespace=False, write_only=True
    )


class EmailSerializer(serializers.Serializer[dict[str, Any]]):
    email = serializers.EmailField(max_length=254)
    turnstile_token = serializers.CharField(
        max_length=4096, required=False, allow_blank=True, write_only=True
    )


class ResetConfirmSerializer(KeySerializer):
    new_password = serializers.CharField(
        max_length=128, trim_whitespace=False, write_only=True
    )


class DetailSerializer(serializers.Serializer[dict[str, Any]]):
    detail = serializers.CharField()

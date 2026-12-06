"""Small builders shared by the tests."""

from __future__ import annotations

from typing import Any

from django.contrib.auth import get_user_model

from apps.collections_app.models import Collection, CollectionMember
from apps.collections_app.workflow import install_default_workflow

User = get_user_model()
PWD = "a-long-enough-password"


def make_collection(
    slug: str = "reglement-wp", prefix: str = "WP", **kw: Any
) -> Collection:
    c = Collection(slug=slug, code_prefix=prefix, **kw)
    c.set_current_language("fr")
    c.name = "Règlement WP"
    c.save()
    install_default_workflow(c)
    return c


def make_user(email: str, **kw: Any) -> Any:
    kw.setdefault("email_confirmed", True)
    return User.objects.create_user(email, PWD, **kw)


def make_member(collection: Collection, email: str, role: str = "moderator") -> Any:
    user = make_user(email)
    CollectionMember.objects.create(collection=collection, user=user, role=role)
    return user


def client_for(user: Any, *, mfa: bool = True) -> Any:
    """An API client with a real JWT; `mfa` sets the second-factor claim."""
    from rest_framework.test import APIClient
    from rest_framework_simplejwt.tokens import AccessToken

    token = AccessToken.for_user(user)
    token["mfa"] = mfa
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
    return client

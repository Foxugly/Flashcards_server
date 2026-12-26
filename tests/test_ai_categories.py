"""The missing names of the categories, translated by Claude in one call."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import pytest

from apps.ai import client as ai_client
from apps.ai.models import AIUsage
from apps.audit.models import ChangeLog
from apps.collections_app import services
from tests.factories import client_for, make_collection, make_member

URL = "/api/v1/collections/reglement-wp/categories/translate/"


@pytest.fixture
def env(db):
    c = make_collection()
    c.categories.all().delete()
    owner, mod = make_member(c, "o@x.be", "owner"), make_member(c, "m@x.be")
    for i, names in enumerate(
        ({"fr": "Ballon"}, {"fr": "Gardien", "nl": "Keeper"}, {"en": "Duel"})
    ):
        services.create_category(
            c,
            owner,
            translations={k: {"name": v} for k, v in names.items()},
            sort_order=i,
        )
    return c, owner, mod


@pytest.fixture
def claude(monkeypatch, settings):
    settings.ANTHROPIC_API_KEY = "test-key"
    calls: list[dict[str, Any]] = []
    reply = {
        "names": [
            {"fr": "X", "nl": "Bal", "en": "Ball"},
            {"fr": "X", "nl": "Doelman", "en": "Goalkeeper"},
        ]
    }

    def create(**kwargs: Any) -> Any:
        calls.append(kwargs)
        return SimpleNamespace(
            content=[SimpleNamespace(type="text", text=json.dumps(reply))],
            stop_reason="end_turn",
            model="m",
            usage=SimpleNamespace(input_tokens=1, output_tokens=1),
        )

    api = SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(create=create)))
    monkeypatch.setattr(ai_client, "_client", lambda **_: api)
    return SimpleNamespace(calls=calls, reply=reply)


def names(response: Any) -> list[dict[str, str]]:
    return [c["name"] for c in response.json()]


def test_only_the_missing_names_are_written(env, claude) -> None:
    c, owner, _ = env
    logs = ChangeLog.objects.count()
    response = client_for(owner).post(URL)
    assert response.status_code == 200, response.content
    assert names(response) == [
        {"fr": "Ballon", "nl": "Bal", "en": "Ball"},
        {"fr": "Gardien", "nl": "Keeper", "en": "Goalkeeper"},  # Keeper is kept
        {"en": "Duel"},  # no name in the reference language: nothing to go by
    ]
    sent = json.loads(claude.calls[0]["messages"][0]["content"].split("\n", 1)[1])
    assert sent == [{"fr": "Ballon"}, {"fr": "Gardien", "nl": "Keeper"}]
    assert "Règlement WP" in claude.calls[0]["system"]
    assert ChangeLog.objects.count() == logs + 3
    assert AIUsage.objects.get().kind == "translate_categories"
    # All there: Claude is not called again.
    assert client_for(owner).post(URL).status_code == 200
    assert len(claude.calls) == 1


@pytest.mark.parametrize("bad", ["", "  ", "x" * 121])
def test_a_bad_answer_writes_nothing(env, claude, bad) -> None:
    c, owner, _ = env
    claude.reply["names"][1]["en"] = bad
    response = client_for(owner).post(URL)
    assert (response.status_code, response.json()["code"]) == (502, "ai_bad_output")
    listed = client_for(owner).get(URL.replace("translate/", ""))
    assert names(listed)[0] == {"fr": "Ballon"}


def test_a_name_typed_meanwhile_is_kept(env, claude, monkeypatch) -> None:
    c, owner, _ = env
    real = services.translate_names

    def slow(*args: Any, **kwargs: Any) -> Any:
        out = real(*args, **kwargs)
        first = c.categories.order_by("sort_order")[0]
        services.update_category(
            first, owner, data={"translations": {"nl": {"name": "De bal"}}}
        )
        return out

    monkeypatch.setattr(services, "translate_names", slow)
    first = names(client_for(owner).post(URL))[0]
    assert first == {"fr": "Ballon", "nl": "De bal", "en": "Ball"}


def test_owner_only(env, claude) -> None:
    assert client_for(env[2]).post(URL).status_code == 403
    assert not claude.calls

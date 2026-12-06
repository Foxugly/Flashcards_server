"""Card translation with Claude, in the context of the collection (2026-12-07)."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import anthropic
import httpx
import pytest

from apps.ai import client as ai_client
from apps.ai.models import AIUsage
from tests.factories import client_for, make_collection, make_member, make_user

URL = "/api/v1/collections/reglement-wp/translate/"
BODY = {
    "source": "fr",
    "target": "nl",
    "texts": {
        "title": "Faute de penalty ?",
        "content": "",
        "explanation": "Art. 17",
        "sanction": "Exclu",
    },
    "answers": ["Oui", "Non"],
}
OUT = {
    "texts": {
        "title": "Strafworpfout?",
        "content": "",
        "explanation": "Art. 17",
        "sanction": "Uitgesloten",
    },
    "answers": ["Ja", "Nee"],
}


class FakeMessages:
    def __init__(self, reply: Any) -> None:
        self.reply = reply
        self.calls: list[dict[str, Any]] = []

    def create(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply


def _message(payload: dict[str, Any], stop: str = "end_turn") -> Any:
    return SimpleNamespace(
        content=[SimpleNamespace(type="text", text=json.dumps(payload))],
        stop_reason=stop,
        model="claude-opus-5-5",
        usage=SimpleNamespace(input_tokens=120, output_tokens=40),
    )


@pytest.fixture
def fake(monkeypatch, settings):
    settings.ANTHROPIC_API_KEY = "test-key"
    messages = FakeMessages(_message(OUT))
    monkeypatch.setattr(
        ai_client,
        "_client",
        lambda: SimpleNamespace(beta=SimpleNamespace(messages=messages)),
    )
    return messages


@pytest.fixture
def env(db):
    c = make_collection()
    c.set_current_language("fr")
    c.description = "Règles du championnat belge de water-polo, arbitrage."
    c.save()
    return c, make_member(c, "o@x.be", "owner"), make_member(c, "m@x.be")


def test_translates_a_card_with_the_collection_as_context(env, fake) -> None:
    c, owner, mod = env
    resp = client_for(mod).post(URL, BODY, format="json")
    assert resp.status_code == 200, resp.content
    assert resp.json() == OUT
    call = fake.calls[0]
    assert call["model"] == "claude-opus-5-5"
    assert call["fallbacks"] == "default"
    assert call["output_config"]["format"]["type"] == "json_schema"
    assert "Règlement WP" in call["system"] and "water-polo" in call["system"]
    # Empty fields are not sent; the card texts travel as data in the user turn.
    sent = json.loads(call["messages"][0]["content"].split("\n", 1)[1])
    assert "content" not in sent["texts"] and sent["answers"] == ["Oui", "Non"]
    usage = AIUsage.objects.get()
    assert (usage.user, usage.collection, usage.input_tokens, usage.output_tokens) == (
        mod,
        c,
        120,
        40,
    )


def test_no_description_no_description_line(env, fake) -> None:
    c, owner, _ = env
    c.set_current_language("fr")
    c.description = ""
    c.save()
    client_for(owner).post(URL, BODY, format="json")
    assert "Description" not in fake.calls[0]["system"]


@pytest.mark.parametrize(
    "change, field",
    [
        ({"target": "de"}, "target"),
        ({"target": "fr"}, "target"),
        ({"answers": ["x"] * 11}, "answers"),
    ],
)
def test_bad_requests_are_refused_before_calling_claude(
    env, fake, change, field
) -> None:
    _, owner, _ = env
    resp = client_for(owner).post(URL, {**BODY, **change}, format="json")
    assert resp.status_code == 400
    assert not fake.calls


def test_not_configured_without_a_key(env, settings) -> None:
    _, owner, _ = env
    settings.ANTHROPIC_API_KEY = ""
    resp = client_for(owner).post(URL, BODY, format="json")
    assert resp.status_code == 503 and resp.json()["code"] == "ai_not_configured"


def test_members_only_with_the_second_factor(env, fake) -> None:
    assert (
        client_for(make_user("x@x.be")).post(URL, BODY, format="json").status_code
        == 404
    )
    _, _, mod = env
    resp = client_for(mod, mfa=False).post(URL, BODY, format="json")
    assert resp.status_code == 403 and resp.json()["code"] == "mfa_required"


def test_upstream_failure_is_a_502_without_detail(env, fake) -> None:
    _, owner, _ = env
    fake.reply = anthropic.APIConnectionError(
        request=httpx.Request("POST", "https://x")
    )
    resp = client_for(owner).post(URL, BODY, format="json")
    assert resp.status_code == 502 and resp.json()["code"] == "ai_unavailable"


def test_a_refusal_is_reported(env, fake) -> None:
    _, owner, _ = env
    fake.reply = _message(OUT, stop="refusal")
    resp = client_for(owner).post(URL, BODY, format="json")
    assert resp.status_code == 502 and resp.json()["code"] == "ai_refused"


def test_an_answer_count_mismatch_is_bad_output(env, fake) -> None:
    _, owner, _ = env
    fake.reply = _message({**OUT, "answers": ["Ja"]})
    resp = client_for(owner).post(URL, BODY, format="json")
    assert resp.status_code == 502 and resp.json()["code"] == "ai_bad_output"


# --- review fixes (2026-12-07) ----------------------------------------------


def test_one_call_fits_in_the_worker_timeout(settings) -> None:
    """gunicorn and nginx stop at 60 s: one attempt, well under it (no retries)."""
    settings.ANTHROPIC_API_KEY = "k"
    real = ai_client._client()
    assert real.max_retries == 0
    assert float(real.timeout) <= 45


def test_gunicorn_has_threads_so_a_slow_call_does_not_take_a_worker() -> None:
    from pathlib import Path

    unit = (
        Path(__file__).resolve().parent.parent
        / "deploy/systemd/flashcards-gunicorn.service"
    ).read_text()
    assert "--threads" in unit


def test_billed_failures_are_recorded_too(env, fake) -> None:
    _, owner, _ = env
    fake.reply = _message({**OUT, "answers": ["Ja"]})
    client_for(owner).post(URL, BODY, format="json")
    fake.reply = _message(OUT, stop="refusal")
    client_for(owner).post(URL, BODY, format="json")
    assert list(
        AIUsage.objects.order_by("at", "pk").values_list("outcome", flat=True)
    ) == [
        "bad_output",
        "refused",
    ]


def test_tokens_of_a_declined_attempt_are_counted(env, fake) -> None:
    _, owner, _ = env
    reply = _message(OUT)
    reply.usage.iterations = [
        SimpleNamespace(type="message", input_tokens=100, output_tokens=30),
        SimpleNamespace(type="fallback_message", input_tokens=120, output_tokens=40),
    ]
    fake.reply = reply
    client_for(owner).post(URL, BODY, format="json")
    usage = AIUsage.objects.get()
    assert (usage.input_tokens, usage.output_tokens, usage.outcome) == (220, 70, "ok")


def test_long_texts_are_refused_before_calling_claude(env, fake) -> None:
    _, owner, _ = env
    body = {**BODY, "texts": {**BODY["texts"], "content": "x" * 5001}}
    assert client_for(owner).post(URL, body, format="json").status_code == 400
    assert not fake.calls

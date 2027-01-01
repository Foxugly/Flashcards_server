"""The Gemini image call: request, answer, errors. No real call: MockTransport."""

from __future__ import annotations

import base64
import json
import logging
from typing import Any

import httpx
import pytest

from apps.ai import gemini
from apps.ai.image_types import AIImage, ImageAIError

KEY = "secret-gemini-key"
OK = {
    "status": "completed",
    "model": "gemini-nano-banana-3",
    "steps": [
        {"type": "thought", "summary": []},
        {
            "type": "model_output",
            "content": [
                {"type": "text", "text": "Voici."},
                {"type": "image", "mime_type": "image/jpeg", "data": "Zmlyc3Q="},
                {"type": "image", "mime_type": "image/jpeg", "data": "bGFzdA=="},
            ],
        },
    ],
    "usage": {
        "total_input_tokens": 300,
        "total_output_tokens": 1680,
        "total_thought_tokens": 120,
    },
}


class Server:
    """Answers each request with the next reply (the last one repeats)."""

    def __init__(self) -> None:
        self.replies: list[Any] = [httpx.Response(200, json=OK)]
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        reply = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        if isinstance(reply, Exception):
            raise reply
        return reply

    @property
    def body(self) -> dict[str, Any]:
        return json.loads(self.requests[-1].content)


@pytest.fixture
def server(monkeypatch, settings) -> Server:
    settings.GEMINI_API_KEY = KEY
    server = Server()
    monkeypatch.setattr(
        gemini,
        "_client",
        lambda: httpx.Client(transport=httpx.MockTransport(server)),
    )
    monkeypatch.setattr(gemini, "RETRY_DELAY_SECONDS", 0)
    return server


def test_request_shape(server) -> None:
    gemini.generate("Une piscine")
    request = server.requests[0]
    assert str(request.url) == (
        "https://generativelanguage.googleapis.com/v1beta/interactions"
    )
    assert request.headers["x-goog-api-key"] == KEY
    assert KEY not in str(request.url) and KEY not in request.content.decode()
    assert server.body == {
        "model": "gemini-nano-banana-3",
        "input": [{"type": "text", "text": "Une piscine"}],
        "response_format": {
            "type": "image",
            "mime_type": "image/jpeg",
            "aspect_ratio": "16:9",
            "image_size": "2K",
        },
        "store": False,
    }


def test_image_is_sent_inline(server) -> None:
    gemini.generate("Plus loin", image=(b"jpeg", "image/jpeg"))
    assert server.body["input"][1] == {
        "type": "image",
        "mime_type": "image/jpeg",
        "data": base64.b64encode(b"jpeg").decode(),
    }


def test_last_image_block_wins_and_usage_adds_thoughts(server) -> None:
    image = gemini.generate("x")
    assert image == AIImage(b"last", "gemini-nano-banana-3", 300, 1800)


NO_IMAGE = {**OK, "steps": [{"type": "model_output", "content": []}]}
ERRORS = [
    (httpx.Response(401, json={}), "image_ai_not_configured", False),
    (httpx.Response(403, json={}), "image_ai_not_configured", False),
    (
        httpx.Response(400, json={"error": {"message": "API_KEY_INVALID"}}),
        "image_ai_not_configured",
        False,
    ),
    # Google quotes the key itself when it is suspended.
    (
        httpx.Response(403, text=f"Consumer 'api_key:{KEY}' has been suspended."),
        "image_ai_not_configured",
        False,
    ),
    # Cut in the middle of the key: no part of it may stay either.
    (httpx.Response(500, text="x" * 490 + KEY), "image_ai_unavailable", False),
    (httpx.Response(400, json={"error": {}}), "image_ai_refused", False),
    (httpx.Response(200, json=NO_IMAGE), "image_ai_refused", True),
    (httpx.Response(200, json=[]), "image_ai_unavailable", False),
    (httpx.Response(200, text="<html>"), "image_ai_unavailable", False),
    (httpx.Response(404, json={}), "image_ai_unavailable", False),
    (httpx.Response(500, text="boom"), "image_ai_unavailable", False),
    (httpx.ReadTimeout("slow"), "image_ai_unavailable", False),
    (httpx.ConnectError("down"), "image_ai_unavailable", False),
]


@pytest.mark.parametrize(("reply", "code", "billed"), ERRORS)
def test_errors(server, caplog, reply, code, billed) -> None:
    server.replies = [reply]
    with (
        caplog.at_level(logging.DEBUG),
        pytest.raises(ImageAIError) as exc,
    ):
        gemini.generate("x")
    assert exc.value.code == code
    assert (exc.value.usage is not None) is billed
    assert len(server.requests) == 1
    assert KEY not in caplog.text and KEY not in str(exc.value)
    assert KEY[:8] not in caplog.text


def test_no_key_makes_no_call(server, settings) -> None:
    settings.GEMINI_API_KEY = ""
    with pytest.raises(ImageAIError) as exc:
        gemini.generate("x")
    assert exc.value.code == "image_ai_not_configured" and not server.requests


@pytest.mark.parametrize("status", [429, 503])
def test_retries_once_on_429_and_503(server, status) -> None:
    server.replies = [httpx.Response(status), httpx.Response(200, json=OK)]
    assert gemini.generate("x").data == b"last"
    server.requests.clear()
    server.replies = [httpx.Response(status)]
    with pytest.raises(ImageAIError) as exc:
        gemini.generate("x")
    assert exc.value.code == "image_ai_unavailable" and len(server.requests) == 2

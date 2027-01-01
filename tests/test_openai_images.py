# ruff: noqa: F811 - fixtures imported from another test module
"""The OpenAI image call, the choice of the service and `try_image`. No real call."""

from __future__ import annotations

import io
import json
import logging
from typing import Any

import httpx
import pytest
from django.core.management import CommandError, call_command
from PIL import Image

from apps.ai import gemini, images, openai_images
from apps.ai.image_types import AIImage, ImageAIError
from apps.ai.models import AIUsage
from apps.illustrations import field, markers
from apps.illustrations.models import CardImage
from tests.test_decors import VIEW, claude, decor  # noqa: F401 - fixtures
from tests.test_gemini_client import Server
from tests.test_illustrations_services import card, env, fake  # noqa: F401
from tests.test_markers import dressed, is_pink, marker, place

KEY = "secret-openai-key"
OK = {
    "model": "gpt-image-2.6-sunburst-2026",
    "data": [{"b64_json": "bGFzdA=="}],
    "usage": {"input_tokens": 300, "output_tokens": 1800},
}
DRAWN = AIImage(b"last", "gpt-image-2.6-sunburst-2026", 300, 1800)


@pytest.fixture
def server(monkeypatch, settings) -> Server:
    settings.OPENAI_API_KEY = KEY
    settings.IMAGE_AI_PROVIDER = "openai"
    server = Server()
    server.replies = [httpx.Response(200, json=OK)]
    monkeypatch.setattr(
        openai_images,
        "_client",
        lambda: httpx.Client(transport=httpx.MockTransport(server)),
    )
    monkeypatch.setattr(openai_images, "RETRY_DELAY_SECONDS", 0)
    return server


def test_two_images_are_an_edit_that_is_not_stored(server) -> None:
    out = openai_images.generate(
        "T", image=(b"a", "image/jpeg"), plan=(b"b", "image/png")
    )
    assert out == DRAWN
    (request,) = server.requests
    assert str(request.url) == "https://api.openai.com/v1/images/edits"
    assert request.headers["authorization"] == f"Bearer {KEY}"
    assert KEY not in request.content.decode()
    assert server.body == {
        "model": "gpt-image-2.6-sunburst",
        "prompt": "T",
        "size": "2048x1152",
        "quality": "high",
        "output_format": "jpeg",
        "images": [
            {"image_url": "data:image/jpeg;base64,YQ=="},
            {"image_url": "data:image/png;base64,Yg=="},
        ],
        "store": False,
    }


def test_a_text_alone_is_a_generation(server) -> None:
    openai_images.generate("T")
    assert server.requests[0].url.path == "/v1/images/generations"
    assert not {"images", "store"} & set(server.body)


@pytest.mark.parametrize(
    ("reply", "code", "billed"),
    [
        (httpx.Response(401, text=KEY), "image_ai_not_configured", False),
        (httpx.Response(403, json={}), "image_ai_not_configured", False),
        (httpx.Response(400, json={"error": {}}), "image_ai_refused", False),
        (httpx.Response(500, text="x" * 490 + KEY), "image_ai_unavailable", False),
        (httpx.Response(200, text="<html>"), "image_ai_unavailable", False),
        (httpx.Response(200, json={**OK, "data": []}), "image_ai_refused", True),
        (httpx.ReadTimeout("slow"), "image_ai_unavailable", False),
    ],
)
def test_errors(server, caplog, reply, code, billed) -> None:
    server.replies = [reply]
    with caplog.at_level(logging.DEBUG), pytest.raises(ImageAIError) as exc:
        openai_images.generate("x")
    assert (exc.value.code, exc.value.usage is not None) == (code, billed)
    assert len(server.requests) == 1 and KEY[:8] not in caplog.text


def test_retries_once_unless_told_not_to(server) -> None:
    server.replies = [httpx.Response(429), httpx.Response(200, json=OK)]
    assert openai_images.generate("x") == DRAWN
    server.requests.clear()
    server.replies = [httpx.Response(429, headers={"x-should-retry": "false"})]
    with pytest.raises(ImageAIError):
        openai_images.generate("x")
    assert len(server.requests) == 1


# --- which service draws -----------------------------------------------------------


def test_gemini_draws_what_openai_cannot(server, fake) -> None:
    assert images.generate("x") == DRAWN and not fake.calls
    server.replies = [httpx.Response(500)]
    assert images.generate("x").model == "gemini-nano-banana-3"
    # Asked by name: no replacement.
    with pytest.raises(ImageAIError):
        images.generate("x", provider="openai")
    # A refused request is not sent elsewhere.
    server.replies = [httpx.Response(400)]
    with pytest.raises(ImageAIError):
        images.generate("x")
    assert len(fake.calls) == 1


def test_the_service_in_use(server, settings) -> None:
    assert images.configured() and images.model() == "gpt-image-2.6-sunburst"
    settings.OPENAI_API_KEY = ""
    assert not images.configured()
    settings.GEMINI_API_KEY = "k"
    assert images.configured() and images.model() == "gemini-nano-banana-3"
    settings.IMAGE_AI_PROVIDER, settings.OPENAI_API_KEY = "gemini", KEY
    settings.GEMINI_API_KEY = ""
    assert not images.configured()


# --- the guide ---------------------------------------------------------------------


def height(m: dict[str, Any]) -> float:
    """How high the figure is, for one metre at its place."""
    view = field.View.parse(VIEW)
    (seen,) = dressed(m)
    plain = Image.new("RGB", field.SIZE, "white")
    x, y, metre = markers.place(view, plain.size, seen)
    image = markers.draw(view, plain, [seen])
    column = [is_pink(image.getpixel((round(x), row))) for row in range(round(y) + 1)]
    return (y - column.index(True)) / metre


def test_only_a_body_hidden_by_the_water_is_drawn_smaller() -> None:
    assert height(marker(size=0.38)) == pytest.approx(0.38 / 1.8, abs=0.05)
    assert height(marker(kind="standing", size=1.8)) == pytest.approx(1.8, abs=0.1)
    (jump, ball) = dressed(marker(z=0.8), marker("B", kind="object"))
    assert markers._compensated(jump, False) is jump
    assert markers._compensated(ball, False) is ball
    (low,) = dressed(marker(size=0.38))
    assert markers._compensated(low, True) is low  # seen from under the water


# --- the trial command -------------------------------------------------------------


def test_a_trial_does_not_change_the_card(
    env, card, decor, fake, server, tmp_path
) -> None:
    place(card, env[2], marker())
    out = tmp_path / "try.jpg"
    args = ["try_image", card.code, "--collection", env[0].slug]
    args += ["--actor", env[2].email, "--provider", "openai", "--output", str(out)]
    call_command(*args, stdout=io.StringIO())
    assert out.read_bytes() == b"last" and not fake.calls
    assert len(json.loads(server.requests[0].content)["images"]) == 2
    assert not CardImage.objects.filter(card=card).exists()
    used = AIUsage.objects.get()
    assert (used.kind, used.outcome) == ("try_image", "ok")
    server.replies = [httpx.Response(500)]
    with pytest.raises(CommandError, match="image_ai_unavailable"):
        call_command(*args)
    assert gemini.generate is fake and not fake.calls

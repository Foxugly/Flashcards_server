# ruff: noqa: F811 - fixtures imported from another test module
"""The collection's reference plan, sent to Gemini with every illustration."""

from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import CommandError, call_command
from PIL import Image

from apps.ai import gemini
from apps.ai.image_types import ImageAIError
from apps.audit.models import ChangeLog
from apps.collections_app import services as coll_services
from apps.illustrations import services
from apps.illustrations.presets import load as load_preset
from tests.factories import client_for
from tests.test_illustrations_services import (  # noqa: F401 - fixtures
    SCENE,
    SVG,
    card,
    env,
    fake,
    jpeg,
    refused,
    run,
    upload,
)

URL = "/api/v1/collections/{}/image-plan/"

WATER_POLO = load_preset("water-polo")["texts"]


def png(color: str = "teal") -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (40, 30), color).save(buf, "PNG")
    return buf.getvalue()


def set_plan(c: Any, owner: Any, data: bytes = b"", name: str = "plan.png") -> Any:
    return coll_services.set_image_plan(
        c, owner, SimpleUploadedFile(name, data or png())
    )


def test_owner_sets_replaces_and_clears_the_plan(env) -> None:
    c, owner, _ = env
    set_plan(c, owner)
    first = c.image_plan.name
    set_plan(c, owner, png("red"))
    assert first != c.image_plan.name
    assert c.image_plan.storage.exists(first)  # kept for the change log
    coll_services.clear_image_plan(c, owner)
    c.refresh_from_db()
    assert not c.image_plan
    assert ChangeLog.objects.filter(field="image_plan").count() == 3


def test_plan_is_reserved_to_the_owner_and_to_images_gemini_reads(env) -> None:
    c, owner, mod = env
    assert refused(set_plan, c, mod)[1] == 403
    assert refused(coll_services.clear_image_plan, c, mod)[1] == 403
    assert refused(set_plan, c, owner, SVG, "p.svg")[0] == "image_format"
    assert refused(set_plan, c, owner, b"nope")[0] == "invalid_image"


def test_generation_sends_the_plan(env, card, fake, run) -> None:
    c, owner, mod = env
    set_plan(c, owner)
    card.refresh_from_db()
    row = run(services.start_generation, card, mod)
    call = fake.calls[0]
    assert call["image"] is None
    data, mime = call["plan"]
    assert mime == "image/png"
    assert Image.open(io.BytesIO(data)).size == (40, 30)
    assert row.prompt.startswith(WATER_POLO["plan_generation"])
    assert "Style BD." in row.prompt


def test_retouch_sends_the_image_then_the_plan(env, card, fake, run) -> None:
    c, owner, mod = env
    set_plan(c, owner)
    source = upload(card, mod)
    row = run(services.start_retouch, source, mod, instruction="Corrige la ligne")
    call = fake.calls[0]
    assert call["image"][1] == "image/jpeg"
    assert call["plan"][1] == "image/png"
    assert WATER_POLO["plan_retouch"] in row.prompt


def test_without_plan_nothing_changes(env, card, fake, run) -> None:
    _, _, mod = env
    row = run(services.start_generation, card, mod)
    assert fake.calls[0]["plan"] is None
    assert WATER_POLO["plan_generation"] not in row.prompt


def test_client_posts_text_image_plan_in_that_order(monkeypatch, settings) -> None:
    settings.GEMINI_API_KEY = "test-key"
    sent: list[Any] = []

    def post(body: Any) -> Any:
        sent.append(body)
        raise ImageAIError("image_ai_unavailable")

    monkeypatch.setattr(gemini, "_post", post)
    with pytest.raises(ImageAIError):
        gemini.generate("T", image=(b"a", "image/jpeg"), plan=(b"b", "image/png"))
    assert [(p["type"], p.get("mime_type")) for p in sent[0]["input"]] == [
        ("text", None),
        ("image", "image/jpeg"),
        ("image", "image/png"),
    ]


def test_api(env) -> None:
    c, owner, mod = env
    api = client_for(owner)
    assert api.get(f"/api/v1/collections/{c.slug}/").json()["image_plan_url"] is None
    url = URL.format(c.slug)
    assert api.post(url, {}, format="multipart").status_code == 400
    res = api.post(
        url, {"image": SimpleUploadedFile("p.png", png())}, format="multipart"
    )
    assert res.status_code == 200, res.content
    assert res.json()["image_plan_url"].startswith("http")
    assert client_for(mod).delete(url).status_code == 403
    assert api.delete(url).json()["image_plan_url"] is None


def test_command_loads_the_plan_next_to_the_file(env, tmp_path) -> None:
    c, owner, _ = env
    (tmp_path / "plan.png").write_bytes(png())
    file = tmp_path / "p.json"
    file.write_text(json.dumps({"image_plan": "plan.png"}), encoding="utf-8")

    def load(*flags: str) -> str:
        out = io.StringIO()
        args = ["--collection", c.slug, "--actor", owner.email, *flags]
        call_command("set_image_prompts", str(file), *args, stdout=out)
        c.refresh_from_db()
        return out.getvalue()

    assert "image_plan" in load("--dry-run")
    assert not c.image_plan
    load()
    name = c.image_plan.name
    assert name
    assert "0 written" in load("--force")  # same image: not written again
    (tmp_path / "plan.png").write_bytes(png("red"))
    load()
    assert c.image_plan.name == name  # filled: kept without --force
    load("--force")
    assert c.image_plan.name != name
    (tmp_path / "plan.png").unlink()
    with pytest.raises(CommandError):
        load("--force")


def test_versioned_plan_and_guidelines_are_accepted(env) -> None:
    c, owner, _ = env
    folder = Path(__file__).parents[1] / "data" / "image-prompts"
    data = json.loads((folder / "reglement-wp.json").read_text(encoding="utf-8"))
    set_plan(c, owner, (folder / data["image_plan"]).read_bytes())
    coll_services.update_collection(
        c, owner, data={k: data[k] for k in ("image_guidelines", "image_avoid")}
    )
    c.refresh_from_db()
    assert c.image_plan.name.endswith(".png")
    assert c.image_guidelines == data["image_guidelines"]


def test_guidelines_limit(env) -> None:
    c, owner, _ = env
    api = client_for(owner)
    url = f"/api/v1/collections/{c.slug}/"
    ok = api.patch(url, {"image_guidelines": "x" * 12000}, format="json")
    assert ok.status_code == 200, ok.content
    too_long = api.patch(url, {"image_guidelines": "x" * 12001}, format="json")
    assert too_long.status_code == 400

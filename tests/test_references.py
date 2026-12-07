"""Reference documents (PDF -> Markdown by Claude) and checks of the cards against
them; a doubt sends the card back to the initial status."""

from __future__ import annotations

import io
import json
from types import SimpleNamespace
from typing import Any

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from pypdf import PdfWriter

from apps.ai import client as ai_client
from apps.ai.models import AIUsage
from apps.audit.models import ChangeLog
from apps.cards import services as card_services
from apps.cards.models import Flashcard
from apps.collections_app.workflow import allowed_transitions
from apps.references.checker import article_exists, cited_articles, corpus_articles
from apps.references.models import CardCheck, CheckRun, ReferenceDocument
from tests.factories import client_for, make_collection, make_member

DOCS = "/api/v1/collections/reglement-wp/documents/"
CHECKS = "/api/v1/collections/reglement-wp/checks/"
RULES = (
    "# Règlement\n\n## 17.4.1\nAu 3e fait personnel, le joueur est exclu.\n\n## 21.2\n…"
)


def _pdf(pages: int) -> bytes:
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=200, height=200)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def _usage() -> Any:
    return SimpleNamespace(
        input_tokens=100,
        output_tokens=50,
        cache_read_input_tokens=900,
        cache_creation_input_tokens=0,
    )


class FakeMessages:
    """`create` answers JSON (checks), `stream` answers text (conversion)."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.verdicts: list[dict[str, Any]] = []
        self.fail = False

    def _message(self, text: str) -> Any:
        return SimpleNamespace(
            content=[SimpleNamespace(type="text", text=text)],
            stop_reason="end_turn",
            model="claude-opus-5-5",
            usage=_usage(),
        )

    def create(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        if self.fail:
            raise ai_client.anthropic.APIConnectionError(request=None)  # type: ignore[arg-type]
        verdict = (
            self.verdicts.pop(0) if self.verdicts else {"verdict": "ok", "issues": []}
        )
        return self._message(json.dumps(verdict))

    def stream(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        page = kwargs["messages"][0]["content"][1]["text"].split(" ")[1]
        message = self._message(f"## Page {page}\n17.4.1 texte")

        class Stream:
            def __enter__(self) -> Any:
                return SimpleNamespace(get_final_message=lambda: message)

            def __exit__(self, *exc: Any) -> None:
                return None

        return Stream()


@pytest.fixture
def fake(monkeypatch, settings):
    settings.ANTHROPIC_API_KEY = "test-key"
    messages = FakeMessages()
    monkeypatch.setattr(
        ai_client,
        "_client",
        lambda **_: SimpleNamespace(beta=SimpleNamespace(messages=messages)),
    )
    return messages


@pytest.fixture
def env(db, django_capture_on_commit_callbacks):
    c = make_collection()
    return c, make_member(c, "o@x.be", "owner"), make_member(c, "m@x.be")


def _upload(api, name: str, data: bytes, **extra: str) -> Any:
    body = {
        "file": SimpleUploadedFile(name, data),
        "title": "Règlement",
        "language": "fr",
    }
    body.update(extra)
    return api.post(DOCS, body, format="multipart")


def _ready_doc(c, owner) -> ReferenceDocument:
    return ReferenceDocument.objects.create(
        collection=c, title="R", language="fr", source_name="r.md",
        source_sha256="x", state="ready", markdown=RULES, created_by=owner,
    )  # fmt: skip


def _card(c, owner, explanation: str) -> Flashcard:
    return card_services.create_card(
        c,
        owner,
        translations={"fr": {"title": "Q", "explanation": explanation}},
        answers=[
            {
                "is_correct": True,
                "sort_order": 1,
                "translations": {"fr": {"text": "Oui"}},
            },
            {
                "is_correct": False,
                "sort_order": 2,
                "translations": {"fr": {"text": "Non"}},
            },
        ],
    )


# --- articles --------------------------------------------------------------------


def test_cited_articles_and_strict_lookup() -> None:
    assert cited_articles("Voir Art. 17.4.1 et l'article 21.2, Artikel 5.") == [
        "17.4.1",
        "21.2",
        "5",
    ]
    assert cited_articles("Articles 17.4 et 17.5") == ["17.4", "17.5"]
    articles = corpus_articles(RULES + "\n\nLe joueur nage 5 m.\n- 6.2 Les remplaçants")
    assert article_exists("17.4.1", articles) and article_exists("21.2", articles)
    assert article_exists("6.2", articles)
    # A bare number in the text is not an article: « 5 m » does not make Art. 5.
    assert not article_exists("5", articles)
    for wrong in ("17.4", "17.41", "117.4", "17.4.1.2"):
        assert not article_exists(wrong, articles)
    assert article_exists("5", corpus_articles("Art.5 Durée du match"))


# --- documents -------------------------------------------------------------------


def test_pdf_is_transcribed_in_chunks_and_not_kept(
    env, fake, django_capture_on_commit_callbacks
) -> None:
    c, owner, _ = env
    with django_capture_on_commit_callbacks(execute=True):
        resp = _upload(client_for(owner), "regles.pdf", _pdf(10))
    assert resp.status_code == 201, resp.content
    doc = ReferenceDocument.objects.get()
    assert (doc.state, doc.pages, doc.pages_done) == ("ready", 10, 10)
    # 8 pages per chunk: two calls, each a PDF document block.
    assert len(fake.calls) == 2
    block = fake.calls[0]["messages"][0]["content"][0]
    assert (
        block["type"] == "document"
        and block["source"]["media_type"] == "application/pdf"
    )
    assert "exactly as printed" in fake.calls[0]["system"]
    assert doc.markdown.startswith("## Page 1")
    assert AIUsage.objects.filter(kind="convert_document").count() == 2
    assert (
        ChangeLog.objects.filter(object_type="document", action="create").count() == 1
    )
    detail = client_for(owner).get(f"{DOCS}{doc.pk}/").json()
    assert detail["markdown"] == doc.markdown


def test_markdown_upload_is_ready_at_once(env, fake) -> None:
    c, owner, mod = env
    resp = _upload(client_for(owner), "regles.md", RULES.encode())
    assert resp.status_code == 201
    assert resp.json()["state"] == "ready" and not fake.calls
    # Moderators read the documents, only the owner adds one.
    assert client_for(mod).get(DOCS).status_code == 200
    assert _upload(client_for(mod), "b.md", b"x").status_code == 403


def test_upload_refusals(env, fake) -> None:
    c, owner, _ = env
    api = client_for(owner)
    assert _upload(api, "a.docx", b"x").json()["code"] == "invalid_document"
    assert _upload(api, "a.pdf", b"not a pdf").json()["code"] == "invalid_document"
    assert _upload(api, "a.md", b"x", language="de").json()["code"] == (
        "language_not_in_collection"
    )
    _upload(api, "a.md", b"x")
    assert _upload(api, "b.md", b"x").json()["code"] == "document_exists"


def test_failed_conversion_says_why(
    env, fake, django_capture_on_commit_callbacks
) -> None:
    c, owner, _ = env

    def broken(**kwargs: Any) -> Any:
        raise ai_client.anthropic.APIConnectionError(request=None)  # type: ignore[arg-type]

    fake.stream = broken
    with django_capture_on_commit_callbacks(execute=True):
        _upload(client_for(owner), "r.pdf", _pdf(2))
    doc = ReferenceDocument.objects.get()
    assert doc.state == "failed" and doc.error


def test_owner_corrects_the_markdown_logged_as_a_digest(env) -> None:
    c, owner, _ = env
    doc = _ready_doc(c, owner)
    resp = client_for(owner).patch(
        f"{DOCS}{doc.pk}/", {"markdown": RULES + "\n## 22"}, format="json"
    )
    assert resp.status_code == 200, resp.content
    row = ChangeLog.objects.get(field="markdown")
    assert set(row.after) == {"length", "sha256"}
    assert client_for(owner).delete(f"{DOCS}{doc.pk}/").status_code == 204
    assert not ReferenceDocument.objects.exists()


# --- checks ----------------------------------------------------------------------


def test_check_needs_a_ready_document(env, fake) -> None:
    c, owner, _ = env
    _card(c, owner, "E")
    resp = client_for(owner).post(CHECKS, {}, format="json")
    assert resp.status_code == 409 and resp.json()["code"] == "no_reference_documents"


def test_bulk_check_ok_and_doubt(env, fake, django_capture_on_commit_callbacks) -> None:
    c, owner, _ = env
    _ready_doc(c, owner)
    good = _card(c, owner, "Exclu. (Art. 17.4.1)")
    bad = _card(c, owner, "Exclu. (Art. 17.4.1)")
    status = card_services.initial_status(c)
    fake.verdicts = [
        {"verdict": "ok", "issues": []},
        {"verdict": "doubt", "issues": [{"language": "fr", "field": "answers",
                                         "article": "17.4.1", "problem": "B aussi."}]},
    ]  # fmt: skip
    with django_capture_on_commit_callbacks(execute=True):
        resp = client_for(owner).post(CHECKS, {}, format="json")
    assert resp.status_code == 202, resp.content
    run = CheckRun.objects.get()
    assert (run.state, run.total, run.done, run.ok, run.doubts) == ("done", 2, 2, 1, 1)
    # The documents are sent once per call, cached.
    system = fake.calls[0]["system"]
    assert (
        system[1]["cache_control"]["type"] == "ephemeral"
        and "17.4.1" in system[1]["text"]
    )
    sent = json.loads(fake.calls[0]["messages"][0]["content"].split("\n", 1)[1])
    assert sent["answers"][0] == {"correct": True, "text": {"fr": "Oui"}}
    latest = client_for(owner).get(CHECKS).json()
    assert latest["doubts"] == 1
    body = (
        client_for(owner)
        .get(f"/api/v1/collections/reglement-wp/cards/{bad.code}/")
        .json()
    )
    assert body["check"] == "doubt"
    assert body["last_check"]["issues"][0]["problem"] == "B aussi."
    assert body["status"]["key"] == status.key
    listed = (
        client_for(owner)
        .get("/api/v1/collections/reglement-wp/cards/?check=doubt")
        .json()
    )
    assert [i["code"] for i in listed["results"]] == [bad.code]
    assert good.checks.get().verdict == "ok"


def test_unknown_article_is_a_doubt_and_sends_the_card_back(
    env, fake, django_capture_on_commit_callbacks
) -> None:
    c, owner, mod = env
    _ready_doc(c, owner)
    card = _card(c, owner, "Exclu. (Art. 17.4.2)")
    # Move it forward first: a doubt brings it back, whatever the transitions.
    step = allowed_transitions(owner, card)[0]
    card_services.transition_card(card, owner, step.to_status.key)
    card.refresh_from_db()
    assert card.status.key != card_services.initial_status(c).key
    with django_capture_on_commit_callbacks(execute=True):
        resp = client_for(mod).post(CHECKS, {"codes": [card.code]}, format="json")
    assert resp.status_code == 202, resp.content
    check = CardCheck.objects.get()
    assert check.verdict == "doubt" and check.moved_to_draft
    assert any(i["article"] == "17.4.2" for i in check.issues)
    card.refresh_from_db()
    assert card.status.key == card_services.initial_status(c).key and not card.active
    assert ChangeLog.objects.filter(field="status", actor=mod).exists()


def test_bulk_is_owner_only_and_one_run_at_a_time(env, fake) -> None:
    c, owner, mod = env
    _ready_doc(c, owner)
    _card(c, owner, "E")
    assert client_for(mod).post(CHECKS, {}, format="json").status_code == 403
    CheckRun.objects.create(collection=c, created_by=owner, card_ids=[], total=0)
    resp = client_for(owner).post(CHECKS, {}, format="json")
    assert resp.status_code == 409 and resp.json()["code"] == "check_running"


def test_a_failing_card_does_not_stop_the_run(
    env, fake, django_capture_on_commit_callbacks
) -> None:
    c, owner, _ = env
    _ready_doc(c, owner)
    _card(c, owner, "E")
    fake.fail = True
    with django_capture_on_commit_callbacks(execute=True):
        client_for(owner).post(CHECKS, {}, format="json")
    run = CheckRun.objects.get()
    assert (run.state, run.errors) == ("done", 1)
    assert CardCheck.objects.get().verdict == "error"


def test_a_moderator_checks_one_card_at_a_time(env, fake) -> None:
    c, owner, mod = env
    _ready_doc(c, owner)
    a, b = _card(c, owner, "E"), _card(c, owner, "F")
    resp = client_for(mod).post(CHECKS, {"codes": [a.code, b.code]}, format="json")
    assert resp.status_code == 403


def test_run_stops_when_its_author_loses_the_right(
    env, fake, django_capture_on_commit_callbacks
) -> None:
    from apps.collections_app.models import CollectionMember
    from apps.references.checker import run_checks

    c, owner, mod = env
    _ready_doc(c, owner)
    card = _card(c, owner, "E")
    run = CheckRun.objects.create(
        collection=c, created_by=mod, card_ids=[card.pk], total=1
    )
    CollectionMember.objects.filter(user=mod).delete()
    run_checks(run.pk)
    run.refresh_from_db()
    assert run.state == "failed" and not fake.calls


def test_archived_cards_are_skipped(env, fake) -> None:
    from apps.references.checker import run_checks

    c, owner, _ = env
    _ready_doc(c, owner)
    card = _card(c, owner, "E")
    run = CheckRun.objects.create(
        collection=c, created_by=owner, card_ids=[card.pk], total=1
    )
    card_services.archive_card(card, owner)
    run_checks(run.pk)
    run.refresh_from_db()
    assert (run.state, run.done, run.total) == ("done", 1, 1) and not fake.calls


def test_bulk_run_stops_when_its_author_is_no_longer_owner(env, fake) -> None:
    from apps.collections_app.models import CollectionMember
    from apps.references.checker import run_checks

    c, owner, _ = env
    _ready_doc(c, owner)
    a, b = _card(c, owner, "E"), _card(c, owner, "F")
    run = CheckRun.objects.create(
        collection=c, created_by=owner, card_ids=[a.pk, b.pk], total=2
    )
    CollectionMember.objects.filter(user=owner).update(role="moderator")
    run_checks(run.pk)
    run.refresh_from_db()
    assert run.state == "failed" and not fake.calls


def test_empty_text_refused_and_failed_upload_can_be_retried(env, fake) -> None:
    c, owner, _ = env
    api = client_for(owner)
    assert _upload(api, "a.md", b"  \n").json()["code"] == "invalid_document"
    ReferenceDocument.objects.create(
        collection=c, title="R", language="fr", source_name="r.md",
        source_sha256=__import__("hashlib").sha256(b"x").hexdigest(),
        state="failed", created_by=owner,
    )  # fmt: skip
    assert _upload(api, "r.md", b"x").status_code == 201
    assert ReferenceDocument.objects.get().state == "ready"


def test_an_error_does_not_hide_the_last_verdict(
    env, fake, django_capture_on_commit_callbacks
) -> None:
    c, owner, _ = env
    _ready_doc(c, owner)
    card = _card(c, owner, "Exclu. (Art. 17.4.1)")
    with django_capture_on_commit_callbacks(execute=True):
        client_for(owner).post(CHECKS, {"codes": [card.code]}, format="json")
    fake.fail = True
    with django_capture_on_commit_callbacks(execute=True):
        client_for(owner).post(CHECKS, {"codes": [card.code]}, format="json")
    body = (
        client_for(owner)
        .get(f"/api/v1/collections/reglement-wp/cards/{card.code}/")
        .json()
    )
    assert body["check"] == "ok" and body["last_check"]["verdict"] == "ok"
    assert CardCheck.objects.filter(verdict="error").count() == 1


def test_article_lookup_is_linear_on_hostile_text() -> None:
    import time

    hostile = (" " * 50_000 + "\n") * 20 + "#" * 100_000 + "*" * 100_000 + "x"
    started = time.monotonic()
    corpus_articles(hostile)
    cited_articles("art " + "1, " * 50_000)
    assert time.monotonic() - started < 2

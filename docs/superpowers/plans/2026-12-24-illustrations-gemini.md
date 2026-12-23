# Illustrations Gemini Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Generate, retouch and choose a card's illustration from the card editor, live in production.

**Architecture:** A new app `apps/illustrations` holds one `CardImage` row per image or attempt; Gemini runs
on the existing background thread (`apps/references/jobs.spawn`). `Flashcard.image` stays the only source of
the displayed image: choosing one points it at the row's file. The SPA gets one component, `card-illustrations`.

**Tech Stack:** Django 6.1 / DRF, httpx (no new dependency), Pillow; Angular 22, Optimus UI 2, Transloco.

**Spec:** `docs/superpowers/specs/2026-12-23-illustrations-gemini-design.md`

## Global Constraints

- Public repos: never a key, a real e-mail or personal data in a file, a commit or a PR.
- Defaults: `GEMINI_IMAGE_MODEL=gemini-nano-banana-3`, `GEMINI_IMAGE_SIZE=2K`, `GEMINI_TIMEOUT_SECONDS=180`,
  `THROTTLE_AI_IMAGE=30/hour`; ratio `16:9`, JPEG, `store: false`.
- One `running` row per card, 4 per collection; stale after 10 minutes (`interrupted`).
- Retry once on 429 / 503 only; never after a timeout.
- Error codes exactly as in spec §6, each with a text in fr, nl and en.
- Every card write goes through `apps/cards/services.py` with a `ChangeRecorder`.
- Google's message goes to the logs only; the key never does. No real Gemini call in the tests.
- Server commands run in `Flashcards_server` with `$env:STATE='DEV'`; `-m pytest … --basetemp=.pytest_tmp`.

## Review Focus

1. A generation ends while the form has unsaved edits → the gallery updates, the edits stay (Task 6).
2. The user moves to another card during a generation → the first card's images never show on the second (Task 6).
3. The card is archived during a generation → the paid image is still kept; `use` answers `card_archived` (Task 3).
4. The file to retouch is missing on disk, or anything unexpected fails in the thread → the row ends `failed`,
   never stuck `running` (Task 3).
5. The collection has no guidelines and no « À éviter » → the prompt has no empty heading (Task 3).

## Files

| Server | Role |
|---|---|
| `apps/illustrations/models.py`, `migrations/0001_initial.py`, `0002_backfill.py` | `CardImage` + existing images |
| `apps/ai/gemini.py` | the HTTP call and its errors, nothing about cards |
| `apps/illustrations/prompts.py` | the three prompts |
| `apps/illustrations/services.py` | start, run, stale, adapt |
| `apps/cards/services.py`, `images.py`, `importer.py` | gallery rows, `use_image`, size rule, import rule |
| `apps/api/views/illustrations.py`, `urls.py` | the five routes |

| Frontend | Role |
|---|---|
| `src/app/features/cards/card-illustrations.component.{ts,html,scss,spec.ts}` | gallery, instruction, polling |
| `card-editor.component.{ts,html,scss}` | hosts it; scene dialog gains « Enregistrer et générer » |

---

### Task 1: `CardImage`, gallery rows and the import rule

**Files:** create `apps/illustrations/` (`apps.py`, `models.py`, migrations 0001 and 0002), `tests/test_illustrations_gallery.py`;
modify `config/settings.py` (INSTALLED_APPS), `apps/cards/services.py`, `apps/cards/importer.py`,
`apps/cards/management/commands/import_cards.py` (report line).

**Interfaces — Produces:**
- `CardImage` with the fields of spec §3; constants `DECK, UPLOAD, GENERATED, RETOUCHED`, `RUNNING, READY, FAILED`;
  `related_name="images"`; ordering `-created_at, -pk`; constraint `cardimage_one_running_per_card`;
  property `is_svg: bool`.
- `cards.services.use_image(card: Flashcard, actor, image: CardImage) -> Flashcard`
- `Report.kept: list[str]` (cards whose chosen image the import left alone).
- Migration helper `backfill(apps, schema_editor)`, safe to run twice.

- [ ] **Step 1: failing tests** in `tests/test_illustrations_gallery.py`:
  - `test_upload_adds_a_gallery_row`: after `set_image(card, mod, png)`, one row: origin `upload`, state `ready`,
    `file.name == card.image.name`.
  - `test_use_switches_the_image_and_logs_once`: two uploads, `use_image` on the first → `card.image.name` is the
    first; exactly one new `ChangeLog` row (`field="image"`); a second identical call adds none.
  - `test_use_refuses`: a `running` row → `image_not_ready` (409); a row of another card → `image_not_ready`;
    an archived card → `card_archived`; a non-member → `forbidden`.
  - `test_clear_keeps_the_gallery`; `test_clone_has_only_its_current_image`.
  - `test_reimport_keeps_a_chosen_image`: import, upload by hand, re-import → image unchanged, `kept == [code]`,
    no second `deck` row for the same digest; with a changed deck file → image still unchanged, one new `deck` row.
  - `test_reimport_still_replaces_a_deck_image`: import, change the deck file, re-import → the image changes.
  - `test_use_a_deck_image_restores_its_fingerprint`: upload, then `use_image` on the deck row →
    `card.image_source_sha256 == row.source_sha256`.
  - `test_backfill`: current image without fingerprint → `upload`; with one → `deck`; old `.svg` from the
    `ChangeLog` → `deck`; missing file → skipped; run twice → same row count.
- [ ] **Step 2:** `-m pytest tests/test_illustrations_gallery.py -q` → fails (no module `apps.illustrations`).
- [ ] **Step 3: implement.** `set_image` and `clone_card` create the row in the same transaction. The import
  decides from the current row: `card.image` set and its row's origin is not `deck` → keep. An existing
  `deck` row with the digest → nothing to add. Dry run writes nothing but still fills `kept`.
- [ ] **Step 4:** same command, plus `tests/test_import_cards.py tests/test_import_fields.py tests/test_card_services.py` → pass;
  `manage.py makemigrations --check --dry-run` → no changes.
- [ ] **Step 5: commit** `feat(illustrations): gallery of card images, chosen images survive a re-import`.

### Task 2: the Gemini client

**Files:** create `apps/ai/gemini.py`, `tests/test_gemini_client.py`; modify `config/settings.py`, `.env.example`,
`apps/ai/client.py` (nothing moved, `APIException` pattern reused).

**Interfaces — Produces:**
- `generate(prompt: str, *, image: tuple[bytes, str] | None = None) -> GeminiImage`
- `GeminiImage(data: bytes, model: str, input_tokens: int, output_tokens: int)`; output = output + thought tokens.
- `GeminiError(code: str, *, usage: GeminiImage | None)`, code in `image_ai_not_configured`, `image_ai_refused`,
  `image_ai_unavailable`; `usage` set when Google answered (billed).
- `_client() -> httpx.Client`, the seam tests replace with a `MockTransport`.

- [ ] **Step 1: failing tests:**
  - `test_request_shape`: URL `…/v1beta/interactions`, key only in `x-goog-api-key`, body has `store is False`,
    `model == "gemini-nano-banana-3"`, `response_format == {"type": "image", "mime_type": "image/jpeg", "aspect_ratio": "16:9", "image_size": "2K"}`.
  - `test_image_is_sent_inline`: `input[1] == {"type": "image", "mime_type": "image/jpeg", "data": <base64>}`.
  - `test_last_image_block_wins`, `test_usage_adds_thoughts`.
  - `test_errors`, parametrised: no key, 401, 403 → `image_ai_not_configured`; 200 without image → `image_ai_refused`;
    400 → `image_ai_refused`; 500, timeout, invalid JSON → `image_ai_unavailable`.
  - `test_retries_once_on_429_and_503`: two calls; `test_never_retries_a_timeout`: one call.
  - `test_key_never_logged`: `caplog.text` does not contain the key for every error above.
- [ ] **Step 2:** run → fails. **Step 3:** implement. **Step 4:** run → passes.
  A 400 for an invalid key carries `API_KEY_INVALID` in its body → `image_ai_not_configured`.
- [ ] **Step 5: commit** `feat(ai): Gemini image client`.

### Task 3: generate, retouch, adapt

**Files:** create `apps/illustrations/prompts.py`, `apps/illustrations/services.py`, `tests/test_illustrations_services.py`;
modify `apps/cards/images.py`.

**Interfaces:**
- Consumes: `gemini.generate`, `GeminiError`, `CardImage`, `jobs.spawn`, `jobs.refresh_connection`, `call_json`, `recorder`.
- Produces:
  - `images.clean_generated(data: bytes) -> ContentFile`: input up to 20 MB; result ≤ `FLASHCARDS_IMAGE_MAX_BYTES`,
    lowering JPEG quality 88 → 80 → 70 → 60; raises `ServiceError("invalid_image")` when unreadable.
  - `services.start_generation(card, actor) -> CardImage`, `services.start_retouch(image, actor, *, instruction: str) -> CardImage`
  - `services.mark_stale(card) -> None`, `services.adapt_scene(card, actor, *, scene: str, instruction: str) -> str`
  - `prompts.generation(collection, scene) -> str`, `prompts.retouch(collection, instruction) -> str`

- [ ] **Step 1: failing tests** (Gemini and Claude faked):
  - `test_generation_prompt`: equals `"<guidelines>\n\n**Scène à illustrer**\n\n<scene>\n\n**À éviter**\n\n<avoid>"`;
    `test_prompt_without_guidelines_has_no_empty_heading` (Review Focus 5).
  - `test_generate_does_not_change_the_card`: row `ready`, origin `generated`, `scene`, `prompt`, `model` stored;
    `card.image` unchanged; no `ChangeLog` row; one `AIUsage` `generate_image` / `ok`.
  - `test_retouch_sends_the_parent`: parent bytes and MIME sent, `parent` and `instruction` stored, `AIUsage` `retouch_image`.
  - `test_refusals`: empty scene → `image_scene_missing`; SVG or non-ready parent → `image_not_retouchable`;
    running on the card, or 4 in the collection → `image_running` (409); no key → `image_ai_not_configured` (503)
    and no row; archived → `card_archived`; non-member → `forbidden`.
  - `test_failed_call_marks_the_row`: `failed` + code; `AIUsage` only when billed (outcome `refused`).
  - `test_unexpected_error_never_leaves_running` and `test_missing_parent_file` → `failed`, `image_ai_unavailable` (Review Focus 4).
  - `test_archived_meanwhile_keeps_the_image` (Review Focus 3).
  - `test_stale_row_fails_and_frees_the_card`: `created_at` 11 minutes ago → `failed` / `interrupted`, a new start works.
  - `test_large_image_is_recompressed`: a noisy JPEG over 5 MB → stored under 5 MB.
  - `test_adapt_scene`: returns Claude's scene, saves nothing, `AIUsage` `adapt_scene`; the system prompt contains
    neither the scene nor the instruction; an answer over 4000 characters → `ai_bad_output`.
- [ ] **Step 2:** run → fails. **Step 3:** implement: the row is created under `select_for_update` on the
  collection, then `on_commit(spawn)`; a finished job writes its result even if the row was marked stale.
- [ ] **Step 4:** run → passes. **Step 5: commit** `feat(illustrations): generate, retouch and adapt`.

### Task 4: the API, then the whole server branch

**Files:** create `apps/api/views/illustrations.py`, `tests/test_api_illustrations.py`; modify `apps/api/urls.py`,
`openapi-schema.yaml` (generated), `CLAUDE.md`, `docs/illustrations-nano-banana.md`, `deploy/README.md`, `deploy/ssm-cloudshell.sh`.

**Interfaces — Produces** (operation ids used by the generated client):
`cards_images_list`, `cards_images_generate`, `cards_images_retouch`, `cards_images_use`, `cards_scene_adapt`;
schemas `CardImageOut` (fields of spec §4), `RetouchRequest`, `SceneAdaptRequest`, `SceneAdaptResponse`.

- [ ] **Step 1: failing tests:** the five routes with their status (200, 202, 202, 200, 200); 404 for a
  non-member; list newest first with `in_use` and `can_retouch`; `prompt` absent; instruction of 0 or 1001
  characters → 400; generation and retouch share the `ai_image` throttle (429), the list is never throttled;
  the list works without a key and marks stale rows; image of another card → 404; list query count constant.
- [ ] **Step 2:** run → fails. **Step 3:** implement, thin views. `adapt` uses the `ai_translate` scope.
- [ ] **Step 4:** regenerate the schema; run the full suite split into parallel groups, `ruff check .`,
  `ruff format --check .`, `makemigrations --check` → all pass.
- [ ] **Step 5: docs.** `ssm-cloudshell.sh` gains a no-echo `GEMINI_API_KEY` prompt like `ANTHROPIC_API_KEY`;
  the guide says the API now calls Gemini and that a re-import keeps a chosen image.
- [ ] **Step 6: commit** `feat(api): card illustrations`.

### Task 5: real check (about $0.10, approved)

- [ ] Local server, scratch database and media, key read from the Claude Code config into the process
  environment, never printed: one generation for WP-01, one retouch of the result. Look at both images; check
  the row, `AIUsage` and size. Confirm the price on Google's pricing page. No retry loop; stop after two images.

### Task 6: the editor

**Files:** `Flashcards_frontend`, branch `feat/illustrations-gemini`: files of the table above;
`openapi/flashcards-api.yaml` + `npm run api:gen`; `src/app/shared/cards/api-errors.ts`; `public/i18n/{fr,nl,en}.json`; `CLAUDE.md`.

**Interfaces — Produces:** `<app-card-illustrations [slug] [code] [archived] [disabled] [scene] (used)="CardDetail" (adapted)="string" />`
and its public method `generate(): void`.

- [ ] **Step 1: failing tests** (`card-illustrations.component.spec.ts`, plus two in the editor spec):
  - selecting a thumbnail sends no request; « Utiliser cette image » posts `use` and emits `used`;
  - polls every 3 s while a row is `running`, stops after, and stops on destroy;
  - the finished image is selected, not used;
  - a failed row shows `errors.<code>` until a newer one is ready;
  - buttons disabled when `disabled` or `archived`; retouch disabled with a hint when `can_retouch` is false;
  - `code` changes during a poll → the late answer of the old card is dropped (Review Focus 2);
  - editor: a finished generation leaves an unsaved title as typed (Review Focus 1);
  - editor: `adapted` opens the scene dialog with the text; « Enregistrer et générer » saves, then generates.
- [ ] **Step 2:** `npx ng test --watch=false` → fails. **Step 3:** implement; upload, remove and « Copier le prompt
  complet » stay; an upload or a removal reloads the gallery.
- [ ] **Step 4:** tests, `npm run build` → pass. Screenshots, desktop and phone width, against the local server of Task 5.
- [ ] **Step 5: commit** `feat(cards): illustrations gallery with Gemini`.

### Task 7: production

- [ ] Final review of both branches, fixes, then push and open both PRs.
- [ ] Write `/flashcards/prod/GEMINI_API_KEY` (`SecureString`), value piped, never displayed; read back name and type only.
- [ ] On the box: `systemctl restart flashcards-env-fetch`; check `grep -c '^GEMINI_API_KEY=' /run/flashcards/.env` → 1. No other command.
- [ ] Server PR: CI green → merge → follow the deploy → `/health/` 200. Then the frontend PR the same way.
- [ ] Check in production without generating: the gallery of a card lists its image. Renaud makes the first image on WP-01.
- [ ] `OPERATIONS.md` (flashcards block) in `foxugly-ops`, by PR; delete the merged local branches.

**Rollback:** delete the SSM parameter and restart env-fetch + gunicorn to cut generation; the images stay.

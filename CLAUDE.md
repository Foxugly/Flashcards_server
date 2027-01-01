# CLAUDE.md

Flashcards_server: Django/DRF API of **Flashcards** — multilingual (fr/nl/en) flashcard
collections for the water-polo rules, edited by a per-collection owner and moderators, with a
per-collection workflow and an append-only change log. SPA: `Foxugly/Flashcards_frontend`.
Fleet-wide ops rules: `~/.claude/CLAUDE.md` and `OPERATIONS.md`. Design: `docs/superpowers/specs/`.

**Public repo:** never commit a secret, a `.env`, or real personal data.

## Layout

- `config/`: settings (`_env()` helpers, `STATE` DEV|PROD required), urls, health, sentry.
- `apps/accounts`: email-only `User` (`email_confirmed`, `ui_language`), register / confirm /
  resend / password reset (Django token generators, **no allauth** — `OPERATIONS.md §3.16`),
  Graph mail backend, per-language mail templates (`<name>.<lang>.txt`, 1st line = subject).
- `apps/api_auth`: JWT + refresh cookie + TOTP, ported from Fleet_server. TOTP is required for
  the superadmin and every collection member (`policy.mfa_required`); tokens carry an `mfa`
  claim, and collection routes refuse a member token without it (403 `mfa_required`).
- `apps/collections_app`: `Collection`, `CollectionMember` (one owner), `Category`,
  `CardStatus` + `StatusTransition` (workflow), `permissions.py` (single source of truth for
  rights), `workflow.py`, `services.py` (owner writes).
- `apps/cards`: `Flashcard` (+ `explanation`), `Answer`, `codes.next_code` (row lock),
  `images.clean_image` (Pillow re-encode; SVG via `svg.clean_svg` allow-list), `importer.py`, `services.py` (every card write).
- `apps/audit`: `ChangeLog` (append-only: model + queryset guard, PostgreSQL trigger refusing
  UPDATE/DELETE), `ChangeRecorder`.
- `apps/api`: REST views under `/api/v1/collections/<slug>/…`, `{code, detail}` errors.
- `apps/ai`: Claude client (`call_json`, streamed `call_text`, `AIUsage` with cache tokens),
  translation of a card or of the missing category names.
- `apps/illustrations`: `CardImage`, the gallery of a card (deck, upload, generated, retouched).
  Files are deleted only by `cards.services.delete_gallery_image` and `decors.delete_image`.
  The image service (`apps/ai/images.py`: `IMAGE_AI_PROVIDER` = `gemini`, the default, or `openai` with Gemini as
  fallback; nothing stored there) draws the saved scene or
  retouches an image on a background thread; `adapt_scene` = Claude rewrites the scene (nothing saved).
  A row `running` for 20 min is marked failed (`interrupted`). `Flashcard.image` stays the only source
  of the displayed image: only `cards.services.use_image` switches it (logged, no file copy).
  **Decors** (`Decor`, `DecorImage`, `decors.py`): empty backdrops drawn by `field.py` from the collection's
  terrain (`terrain.py`; data in `presets/*.json`, no dimension nor kind of object in the code: `objects.py`,
  `curves.py`; older saved terrains go through `terrain_v1.upgraded`; `assist.py`: Claude proposes an object, a marking or a
  shape from words or a photo, nothing saved), validated by the owner; a card with a decor has its scene drawn on
  it, then checked (`review.py`: lines by code, people by Claude), with one automatic second try.
  Design: `docs/superpowers/specs/2026-12-25-decors-design.md`.
  **Left and right** are always those of the picture (`prompts.SIDES`); where the goal, the table… are comes from
  the decor's camera (`legend.py`), goes to the image service and Claude and wins over what the texts say
  (not with markers: `prompts._on_markers` stays short, and `markers.ENLARGED` draws swimmers smaller than life
  because the services enlarge them).
  They still come back 1.5 to 2 times too large: `resize.py` finds each swimmer and ball in the finished image and
  pastes it at its true size on its marker (all or none; a failure is a `scale` error, so a second try). A marker's
  `bounce` = where it hit something (shown there, with a burst and an arrow to the marker), `comes_from` = who sent it (an
  arrow from them): drawn by the code, never by the service.
  **Series** (`batches.py`): the owner's `ImageBatch` draws up to 100 cards on two threads (scene checked by
  Claude first: a contradiction holds the card; three service failures in a row stop it); no card changes.
  `views.base.illustration_state` = todo / review / done; `cards/thumbs.py` = small images made on first use;
  `ILLUSTRATION_COST_USD` = the measured cost per card shown before a batch.
- `apps/play`: the player mode (`/api/v1/play/<slug>/…`, open to guests; page `/<slug>/play`).
  The owner can change the slug: the former address then stops working. `Collection.play_access` =
  public (default) / account / closed; only `active` cards, the right answer only after choosing; the team may
  also play drafts. `Game` / `GameAnswer` = scores, `CardMark` = questions to see again, of accounts only. `CardReport` = a mistake reported by any player
  (guests too, throttle `play_report`, 20 open per card); the team sees the comment, never who wrote it. Own throttle `play`.
- `apps/references`: reference documents (a PDF is transcribed to Markdown by Claude, 8 pages
  per call, on a background thread — the file itself is not kept), card checks (`CheckRun`,
  `CardCheck`): answer + explanation of every language against the documents (cached), plus
  a strict lookup of every cited article number; a doubt → `send_back_to_initial` (forced,
  logged). Threads die with the worker: runs silent for 20 min are marked failed.

## Rules that are easy to break

- **Every write goes through a service** (`apps/*/services.py`), which logs through one
  `ChangeRecorder` flushed at the end of the same transaction. Views never save models.
- Never add a nullable FK with `SET_NULL` on `ChangeLog`: the trigger forbids the UPDATE.
- `Flashcard.status_allows_active` mirrors `status.allows_active` (DB CHECK `NOT active OR
  status_allows_active`): services keep it in sync when a card moves or a status changes.
- Status changes only via `transition_card` (defined transitions + role), never `update_card`.
- Non-member → 404, member lacking the right → 403.

## Commands (Windows)

- Tests: `$env:STATE='DEV'; .venv/Scripts/python.exe -m pytest -q --basetemp=.pytest_tmp`
  (PostgreSQL-only tests — trigger, code race — run in CI)
- Lint: `.venv/Scripts/python.exe -m ruff check .` / `ruff format .`
- Migrations check: `manage.py makemigrations --check --dry-run`
- Schema: `manage.py spectacular --file openapi-schema.yaml --validate` (test + CI compare it)
- Lock: `uv pip compile requirements.in --generate-hashes --universal --python-version 3.14 -o requirements.txt`
- Install: `pip install --require-hashes --no-deps -r requirements.txt` then `pip install -r requirements-dev.txt`
- First collection: `manage.py createsuperuser`, then
  `manage.py create_collection --slug reglement-wp --prefix WP --owner <email> --name-fr "Règlement WP"`
  (or `POST /api/v1/collections/` as superadmin).
- Import a deck (re-runnable, keyed on the card id, owner only, `--dry-run` first):
  `manage.py import_cards data/flashcards-water-polo --collection reglement-wp --actor <owner email>`.
  The deck is the source of truth for the reference-language texts, answers, category, level,
  reference and image; other languages, status and `active` are never touched; an unchanged
  card is not written (no log row). An image chosen by hand (not from the deck) is never replaced:
  the deck's one only joins the gallery. `data/**` is byte-exact (`-text`): never edit a deck text.
- The back of a card is **one translated text, the explanation**: the deck's `sanction` and
  `reference` are merged into it (`apps/cards/verso.py`, « Sanction : … (Art. …) »; migration
  `cards.0005` merged the existing cards, logged under the owner).
- Illustration prompts (collection `image_guidelines` / `image_avoid`, card `image_prompt`, French):
  `manage.py set_image_prompts data/image-prompts/reglement-wp.json --collection reglement-wp
  --actor <owner email>` fills only empty fields (`--force` overwrites, `--dry-run` first).
  `image_plan` (owner, Configuration screen or the same file) = scaled plan of the field, sent to Gemini
  after the prompt with every generation and retouch; a wrong plan makes every image wrong.
  The same file loads the `decors` (images in `data/image-prompts/decors/`, never validated by the
  command) and `card_decors`; codes match by number (WP-06 = WP-006).
- Illustrations: in the card editor (`GEMINI_API_KEY`, `OPENAI_API_KEY` in SSM, `THROTTLE_AI_IMAGE`; `manage.py try_image`
  draws a card into a file to compare the two),
  or from Claude Code with the `nano-banana` MCP server: `docs/illustrations-nano-banana.md`. Tests
  never call them (`tests/conftest.py` empties the keys).

## Ops (live since 2026-12-06)

Port 8015, Redis db 13, vhosts `flashcards-api` / `flashcards.foxugly.com`, own Unix user
`flashcards` (Fleet model), SSM `/flashcards/prod`. No Celery: mails go out on a background
thread (`FLASHCARDS_MAIL_ASYNC`). Card images in `/srv/flashcards/media` (outside the code
tree, served by nginx `/media/` with a sandbox CSP; setgid `www-data`: never chmod upload
directories, `FILE_UPLOAD_DIRECTORY_PERMISSIONS = None`). Box commands only through the
`flashcards_manage` helper (`UMask=0027`). Fleet doc: `OPERATIONS.md §2` (flashcards block).

**Runbook: `deploy/README.md`** (deploy flow, bootstrap, `flashcards_manage` helper, secret
rotation, rollback). Deploy = push to `main` → `.github/workflows/deploy.yml` (calls `ci.yml`,
OIDC role `flashcards-deploy`, S3 bundle, SSM). Units `flashcards-env-fetch` /
`flashcards-gunicorn`; guards in `tests/test_deploy_files.py`, `test_deploy_scripts.py`,
`test_workflows.py` (the bash ones take a few minutes on Windows).

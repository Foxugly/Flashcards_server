# Flashcards_server (API) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The Django/DRF API of Flashcards phase 1: email-only accounts with JWT + TOTP,
multilingual collections/categories/flashcards/answers, per-collection owner/moderator rights,
flag rules, and an append-only change log.

**Architecture:** One Django project cloned from **Fleet_server** (settings via `_env()`,
`STATE`, health, Sentry, JWT + refresh cookie + TOTP in `apps/api_auth`), plus the email-only
user and email flows of **trainingmanager_server** (`customuser/email_tokens.py`,
`tools/email.py`). Every content write goes through a service layer that writes the
`ChangeLog` rows in the same transaction. Translations via django-parler.

**Tech Stack:** Python 3.14, Django 6.1, DRF 3.18, simplejwt 5, drf-spectacular, django-parler 2.4,
Pillow, django-cors-headers, psycopg 3, gunicorn, sentry-sdk 3, segno, cryptography, msal + httpx
(Graph mail). Tests: pytest-django. Lint: ruff (Fleet's `ruff.toml`).

**Spec:** `docs/superpowers/specs/2026-12-06-flashcards-design.md`

Plans 2 (Flashcards_frontend) and 3 (deploy on the box) follow this one.

## Global Constraints

- Repo `D:\Projects\PycharmProjects\Flashcards_server`, GitHub `Foxugly/Flashcards_server` (public), branch `main`.
- **Public repo: no secret, no real person data, no `.env`** in any tracked file.
- Python **3.14**; lock: `uv pip compile requirements.in --generate-hashes --universal --python-version 3.14 -o requirements.txt`.
- `STATE` (DEV|PROD) required, no default; `config.settings_test` sets DEV.
- Redis **db 13** (`redis://127.0.0.1:6379/13`), cache `KEY_PREFIX="flashcards-cache"`. **No Celery.**
- Content languages: `fr`, `nl`, `en` (`LANGUAGES`, `PARLER_LANGUAGES`, `PARLER_DEFAULT_LANGUAGE_CODE="fr"`, `hide_untranslated=False`).
- **No allauth** (`OPERATIONS.md §3.16`): `AUTH_USER_MODEL="accounts.User"`, email-only, `email_confirmed`.
- Image: ≤ **5 MB**, JPEG/PNG/WebP only, re-encoded by Pillow (EXIF dropped), `Image.MAX_IMAGE_PIXELS = 40_000_000`.
- Level: `1 ≤ level ≤ collection.max_level`, `max_level` default **3**.
- Codes: `f"{code_prefix}-{n:03d}"` (`WP-001`), unique per collection, never reused.
- Flag rules: `validated` ⇒ ≥ 1 correct answer; **`active` ⇒ `validated`** (DB `CHECK (NOT active OR validated)`); unvalidating an active card deactivates it (2 log rows); activating an unvalidated card → 400 `card_not_validated`.
- The change log is never updated or deleted (model guard + PostgreSQL trigger), never written by the admin or the API.
- Tests run on PostgreSQL 16 in CI (Postgres image from the Actions cache, as steps — copy Fleet's `ci.yml`).
- API under `/api/v1/`, health at `/health/`, OpenAPI committed as `openapi-schema.yaml`.
- Error body shape everywhere: `{"code": "<snake_case>", "detail": "<human text>"}` (Fleet `_error`).

## Review Focus

1. **Two moderators create a card at the same time** → distinct codes, no IntegrityError (Task 6: `test_next_code_is_serialised`).
2. **Removing the last correct answer of a validated card** → refused 400 `validated_needs_correct_answer`, nothing logged (Task 8).
3. **A translation for a language the collection does not use** (`de`) → 400 `language_not_in_collection` (Task 8).
4. **A non-image / oversized / decompression-bomb upload** → 400 `invalid_image`, old image intact (Task 8).
5. **A category id from another collection** → 400 `category_not_in_collection` (Task 8); a removed moderator's next request → 404, like any non-member (Task 9).

---

## File structure

```
config/            settings.py, settings_test.py, urls.py, wsgi.py, health.py, sentry.py, sentry_scrub.py   (from Fleet)
apps/accounts/     models.py (User, UserManager), admin.py, email_tokens.py, mail.py (GraphEmailBackend),
                   views.py + serializers.py + urls.py (register, confirm, resend, password reset, me/language),
                   templates/accounts/email/*.txt
apps/api_auth/     from Fleet: mfa.py, models.py, refresh_cookie.py, serializers.py, sessions.py, throttles.py, views.py, urls.py
apps/collections_app/ models.py (Collection, CollectionMember, Category), permissions.py, management/commands/create_collection.py
apps/cards/        models.py (Flashcard, Answer), codes.py (next_code), images.py (clean_image), services.py
apps/audit/        models.py (ChangeLog), recorder.py (ChangeRecorder), migrations/0002_append_only_trigger.py
apps/api/          serializers.py, views/ (collections.py, members.py, categories.py, cards.py, changelog.py), filters.py, urls.py
tests/             one test module per task
deploy/            (plan 3)
```

App label note: Django's `django.contrib.collections` does not exist, but `collections` clashes with
the stdlib module name — the app is `apps.collections_app`, label `collections_app`.

---

### Task 1: Project skeleton (Fleet clone) + health

**Files:**
- Create: `manage.py`, `config/*` (copy from `Fleet_server/config/`, drop `celery.py`), `ruff.toml`, `pytest.ini`, `conftest.py`, `.gitignore`, `.gitattributes`, `.env.example`, `requirements.in`, `requirements.txt`, `requirements-dev.txt`, `CLAUDE.md`, `README.md`, `.github/workflows/ci.yml`, `.github/workflows/dependabot-automerge.yml`, `.github/dependabot.yml`
- Test: `tests/test_health.py`, `tests/test_settings.py`

**Interfaces:**
- Produces: `config.settings` (env helpers `_env`, `_env_bool`, `_env_list`), `GET /health/` → `{"status":"ok","version":RELEASE}`.

- [ ] **Step 1:** `git init -b main`, add remote `https://github.com/Foxugly/Flashcards_server.git`; copy the files listed above from Fleet_server. In `settings.py`: rename every `fleet`/`FLEET_` to `flashcards`/`FLASHCARDS_` (DB name/user `flashcards`, cookie `flashcards_refresh`, `FLASHCARDS_MFA_ISSUER="Flashcards"`), Redis db 13, delete all `CELERY_*`, the collectors' settings and `INTERVALS`; `INSTALLED_APPS` add `"parler"`, `"apps.accounts"`, `"apps.collections_app"`, `"apps.cards"`, `"apps.audit"`, `"apps.api"` (keep `apps.api_auth`); `AUTH_USER_MODEL="accounts.User"`; `LANGUAGE_CODE="fr"`, `LANGUAGES=[("fr","Français"),("nl","Nederlands"),("en","English")]`, `LOCALE_PATHS=[BASE_DIR/"locale"]`; `PARLER_*` per Global Constraints; `MEDIA_URL="/media/"`, `MEDIA_ROOT=_env("MEDIA_ROOT", str(BASE_DIR/"media"))`; `FRONTEND_URL=_env("FRONTEND_URL","http://localhost:4200")`; email: `EMAIL_BACKEND` from env (default console; PROD refuses console), `GRAPH_TENANT_ID/GRAPH_CLIENT_ID/GRAPH_CLIENT_SECRET/DEFAULT_FROM_EMAIL`; add `django.contrib.admin`; add throttle rates `register: 10/hour`, `email: 5/hour`. `requirements.in` = Fleet's minus celery/redis-celery/requests/PyYAML/packaging, plus `django-parler>=2.4,<3`, `Pillow>=12,<13`, `msal>=1.31,<2`, `httpx>=0.28,<1`, `redis` (cache). Lock with uv.
- [ ] **Step 2:** Copy Fleet's `tests/test_health.py` and the STATE/SECRET_KEY/ALLOWED_HOSTS/REDIS_URL cases of `tests/test_settings.py`; adapt names. Add `test_redis_db_is_13` asserting the default `REDIS_URL` ends with `/13` and `test_no_celery` asserting `"celery"` not importable from `config`.
- [ ] **Step 3:** Create venv on Python 3.14 (`C:\Users\Renaud\AppData\Local\Python\pythoncore-3.14-64\python.exe -m venv .venv`), install the lock + dev reqs. Run `pytest -q` → PASS; `ruff check .` → clean.
- [ ] **Step 4:** `ci.yml` = Fleet's with `DB_NAME: flashcards`, `POSTGRES_DB=flashcards`, the gunicorn-args step pointed at `deploy/systemd/flashcards-gunicorn.service` **commented out until plan 3** (with a `# TODO plan 3` line). `dependabot.yml` = Fleet's (pip + github-actions, weekly, grouped). Commit `chore: project skeleton from Fleet_server`.

### Task 2: Email-only user

**Files:** Create `apps/accounts/{__init__,apps,models,admin}.py`, migration `0001`. Test `tests/test_user_model.py`.

**Interfaces:**
- Produces: `accounts.User(email: unique EmailField, first_name, last_name, email_confirmed: bool=False, ui_language: CharField(2, choices fr/nl/en, default "fr"), is_active, is_staff, date_joined)`, `USERNAME_FIELD="email"`, `REQUIRED_FIELDS=[]`; `User.objects.create_user(email, password=None, **extra)`, `create_superuser(email, password, **extra)` (sets `email_confirmed=True`); emails lower-cased on save.

- [ ] **Step 1:** Tests: `test_create_user_by_email` (no username arg, `email_confirmed is False`), `test_email_is_unique_case_insensitive` (`A@x.be` then `a@x.be` → IntegrityError), `test_create_superuser_confirmed`, `test_admin_changelist_loads` (superuser client GET `/admin/accounts/user/` → 200).
- [ ] **Step 2:** Run → FAIL. Implement per `OPERATIONS.md §3.16` (custom `UserAdmin` email-based). `makemigrations accounts`. Run → PASS. Commit `feat(accounts): email-only user`.

### Task 3: JWT login + mandatory TOTP for staff roles (port of Fleet `api_auth`)

**Files:** Copy `Fleet_server/apps/api_auth/*` (+ migrations, `management/commands/reset_mfa.py`); copy `Fleet_server/tests/{test_auth,test_auth_hardening,test_mfa,test_mfa_lockout,mfa_helpers}.py`. Modify `config/urls.py`.

**Interfaces:**
- Consumes: `accounts.User`.
- Produces: `POST /api/v1/auth/login/` `{email, password, remember_me}`; `mfa/setup/`, `mfa/setup/confirm/`, `mfa/verify/`, `refresh/`, `logout/`, `GET /api/v1/auth/me/` → `{id, email, first_name, last_name, ui_language, is_superuser, mfa_enabled, memberships: [{collection_id, slug, role}]}`. Function `apps.api_auth.policy.mfa_required(user) -> bool` = `user.is_superuser or user.memberships.exists()` (`related_name="memberships"`, Task 5).

- [ ] **Step 1:** Port: field `username` → `email` in serializers, throttles (`login_username` scope keyed on lower-cased email) and `provisioning_uri`. Login: wrong creds and unconfirmed email both return 400 `invalid_credentials` (no account enumeration); if `mfa_required(user)` → existing Fleet MFA flow; else tokens directly. Until Task 5 exists, `mfa_required` returns `user.is_superuser`; Task 5 Step 3 completes it.
- [ ] **Step 2:** Adapt the copied tests to email; add `test_unconfirmed_email_cannot_login`, `test_player_without_membership_logs_in_without_mfa`, `test_superuser_must_enrol_mfa`. Run → PASS. Commit `feat(auth): JWT + TOTP from Fleet, email login`.

### Task 4: Register, confirm, resend, password reset, UI language

**Files:** Create `apps/accounts/{email_tokens,mail,serializers,views,urls}.py`, `apps/accounts/templates/accounts/email/{confirm,reset}_{subject,body}.txt`, `locale/{fr,nl,en}/LC_MESSAGES/django.po` (compile in CI step `compilemessages` before tests). Test `tests/test_account_flows.py`.

**Interfaces:**
- Produces (all under `/api/v1/auth/`, AllowAny, throttled): `register/` `{email, password, first_name, last_name, ui_language}` → 201 (always same body, even if the email exists: then nothing is created and no mail); `confirm/` `{key}` → 200 / 400 `invalid_key`; `resend/` `{email}` → 200 always; `password/reset/` `{email}` → 200 always; `password/reset/confirm/` `{key, new_password}` → 200 / 400. `PATCH /api/v1/auth/me/` `{first_name, last_name, ui_language}` (authenticated). Links: `{FRONTEND_URL}/{lang}/confirm/{key}` and `/{lang}/reset/{key}`. `apps.accounts.mail.GraphEmailBackend` = tm's `tools/email.py`.

- [ ] **Step 1:** Copy tm `customuser/email_tokens.py` verbatim (import `User` lazily). Tests: `test_register_sends_confirmation_in_user_language` (`ui_language="nl"` → `mail.outbox[0].subject` is the NL subject), `test_register_existing_email_is_silent`, `test_confirm_key_single_use`, `test_reset_key_not_valid_for_confirm`, `test_password_validators_apply` (11-char password → 400), `test_patch_me_language`.
- [ ] **Step 2:** Run → FAIL. Implement; render mails inside `translation.override(user.ui_language)`. Run → PASS. Commit `feat(accounts): registration and email flows`.

### Task 5: Collections, members, categories

**Files:** Create `apps/collections_app/{apps,models,permissions,admin}.py`, `management/commands/create_collection.py`, migration. Test `tests/test_collections.py`.

**Interfaces:**
- Produces:
  - `Collection(TranslatableModel)`: `slug` (unique SlugField), `code_prefix` (CharField 10, `^[A-Z0-9]{1,10}$`), `languages` (JSONField, default `["fr","nl","en"]`, validated ⊆ settings languages, non-empty, unique), `max_level` (PositiveSmallIntegerField default 3, 1–10), `next_number` (PositiveIntegerField default 1), `created_at`, `updated_at`; translated `name` (200), `description` (Text, blank). `reference_language` property = `languages[0]`.
  - `CollectionMember`: `collection` FK (`related_name="members"`), `user` FK (`related_name="memberships"`), `role` (`"owner"|"moderator"`), `created_at`; `UniqueConstraint(collection,user)`, `UniqueConstraint(collection, condition=Q(role="owner"), name="one_owner_per_collection")`.
  - `Category(TranslatableModel)`: `collection` FK (`related_name="categories"`), `sort_order`, translated `name` (120).
  - `permissions.membership(user, collection) -> CollectionMember | None`; `can_edit(user, collection) -> bool` (owner, moderator or superuser); `is_owner(user, collection) -> bool` (owner or superuser).
  - `manage.py create_collection --slug reglement-wp --prefix WP --owner <email> --name-fr "…"`.
- [ ] **Step 1:** Tests: `test_one_owner_per_collection` (second owner → IntegrityError), `test_member_unique`, `test_languages_validation` (`["fr","de"]` → ValidationError on `full_clean`), `test_permissions_matrix` (owner/moderator/stranger/superuser × `can_edit`/`is_owner`), `test_create_collection_command`.
- [ ] **Step 2:** Run → FAIL; implement; finish `mfa_required` (Task 3). Run → PASS. Commit `feat(collections): collections, members, categories`.

### Task 6: Flashcards, answers, code allocation

**Files:** Create `apps/cards/{apps,models,codes,admin}.py`, migration. Test `tests/test_cards_models.py`.

**Interfaces:**
- Produces:
  - `Flashcard(TranslatableModel)`: `collection` FK (`related_name="cards"`, PROTECT), `code` CharField(20), `category` FK Category (PROTECT, null=True), `level` PositiveSmallIntegerField(default 1), `image` ImageField(`upload_to=card_image_path`, blank), `active`/`validated` (False), `archived_at` (null), `created_by`/`updated_by` FK User (SET_NULL), timestamps; translated `title` (250), `content` (Text, blank). Constraints: `UniqueConstraint(collection, code)`, `CheckConstraint(condition=Q(active=False)|Q(validated=True), name="active_requires_validated")`, `CheckConstraint(level__gte=1)`. Method `missing_languages() -> list[str]` (collection languages with no non-empty `title`), `correct_answer_count() -> int`.
  - `Answer(TranslatableModel)`: `flashcard` FK (`related_name="answers"`, CASCADE), `is_correct`, `sort_order`; translated `text` (500).
  - `card_image_path(instance, filename) -> str` = `f"cards/{collection_id}/{uuid4().hex}{ext}"` (never overwrites — old files stay for the log).
  - `codes.next_code(collection) -> str`: in `transaction.atomic()`, `select_for_update()` the collection row, format `f"{prefix}-{n:03d}"`, increment `next_number`.
- [ ] **Step 1:** Tests: `test_active_requires_validated_db_constraint` (`Flashcard.objects.filter(pk=…).update(active=True)` on unvalidated → IntegrityError), `test_codes_sequence` (`WP-001`, `WP-002`), `test_next_code_is_serialised` (`@pytest.mark.django_db(transaction=True)`, Postgres only via `skipif(connection.vendor != "postgresql")`, 2 threads → 2 distinct codes), `test_code_unique_per_collection_only`, `test_missing_languages`.
- [ ] **Step 2:** Run → FAIL; implement; Run → PASS. Commit `feat(cards): flashcard and answer models`.

### Task 7: Append-only change log

**Files:** Create `apps/audit/{apps,models,recorder,admin}.py`, migrations `0001_initial`, `0002_append_only_trigger`. Test `tests/test_audit.py`.

**Interfaces:**
- Produces:
  - `ChangeLog`: `at` (auto_now_add, indexed), `actor` FK User (PROTECT), `collection` FK (PROTECT), `flashcard` FK (SET_NULL, null), `flashcard_code` CharField(20, blank), `object_type` (`flashcard|answer|category|collection|member`), `object_id` (PositiveBigInteger), `action` (`create|update|archive|restore|delete`), `language` (CharField 2, blank), `field` (CharField 50, blank), `before`/`after` (JSONField, null), `request_id` (UUIDField, indexed). Ordering `-at, -id`.
  - `save()` raises `ChangeLogImmutable` if `self.pk` is set; `delete()` and queryset `update()`/`delete()` (custom manager/queryset) raise too.
  - Migration 0002: `RunSQL` (only when `schema_editor.connection.vendor == "postgresql"`, via `RunPython` wrapper) creating `flashcards_changelog_immutable()` trigger function + `BEFORE UPDATE OR DELETE ON audit_changelog FOR EACH ROW` raising an exception; reverse drops it.
  - Admin: registered read-only (`has_add/change/delete_permission → False`).
  - `ChangeRecorder(actor, collection)` (context object, one `request_id`): `.field(obj, field, before, after, *, language="", flashcard=None, action="update")` (skips when `before == after`), `.created(obj, snapshot: dict, flashcard=None)`, `.action(obj, action, flashcard=None)`, `.flush()` (bulk_create). Values are JSON-safe (images → their storage name, FK → id).
- [ ] **Step 1:** Tests: `test_changelog_cannot_be_updated` / `..._deleted` (model + queryset), `test_postgres_trigger_blocks_raw_update` (Postgres only: raw `UPDATE audit_changelog …` → `django.db.utils.InternalError`/`DatabaseError`), `test_admin_is_read_only`, `test_recorder_skips_unchanged`.
- [ ] **Step 2:** Run → FAIL; implement; Run → PASS. Commit `feat(audit): append-only change log`.

### Task 8: Card services (all writes + logging + rules)

**Files:** Create `apps/cards/{services,images}.py`, `apps/collections_app/services.py`. Test `tests/test_card_services.py`, `tests/test_collection_services.py`.

**Interfaces:**
- Consumes: Tasks 5–7.
- Produces (`apps.cards.services`, each `@transaction.atomic`, each logs through one `ChangeRecorder`, raises `ServiceError(code, detail)`):
  - `create_card(collection, actor, *, category_id, level, translations: dict[lang, {title, content}], answers: list[{is_correct, sort_order, translations: {lang: {text}}}]) -> Flashcard`
  - `update_card(card, actor, *, data: dict) -> Flashcard` — `data` may hold `category_id`, `level`, `translations`, `answers` (full list; items with `id` update, without `id` create, missing ids delete), `validated`, `active`, `code` (owner only).
  - `set_image(card, actor, uploaded_file) -> Flashcard`, `clear_image(card, actor) -> Flashcard` (old file **not** deleted).
  - `archive_card(card, actor)`, `restore_card(card, actor)` (restore: owner only).
  - `images.clean_image(uploaded_file) -> ContentFile` (verify, size ≤ 5 MB, format ∈ JPEG/PNG/WebP, re-encode same format, drop EXIF; else `ServiceError("invalid_image")`).
  - `apps.collections_app.services`: `update_collection`, `add_member(collection, actor, email, role="moderator")` (user must exist and be `email_confirmed`, else `user_not_found`), `remove_member`, `create_category`, `update_category`, `delete_category` (refused `category_in_use` if cards use it) — all logged.
- Error codes: `language_not_in_collection`, `category_not_in_collection`, `level_out_of_range`, `card_not_validated` (activate unvalidated), `validated_needs_correct_answer` (validate with 0 correct, or answers update that leaves a validated card with 0 correct), `code_taken`, `forbidden` (moderator changing `code`/restoring), `invalid_image`, `card_archived` (edit an archived card).
- Rule: `validated: false` on an active card ⇒ also `active=False`, logged as two rows (`validated`, `active`).
- [ ] **Step 1:** Tests (one per rule/code above, plus): `test_update_logs_one_row_per_changed_field_and_language` (change `title.nl` and `level` → 2 rows, same `request_id`), `test_unvalidate_deactivates_and_logs_both`, `test_answer_diff_logged` (create/update/delete answer → rows with `object_type="answer"`), `test_image_replace_keeps_old_file` (old path still exists in storage; log `before`=old name), `test_decompression_bomb_rejected`, `test_failed_update_logs_nothing` (rule violation → no ChangeLog rows, card unchanged), `test_add_member_unconfirmed_user_refused`.
- [ ] **Step 2:** Run → FAIL; implement; Run → PASS. Commit `feat(cards): services with rules and change logging`.

### Task 9: REST API + permissions + OpenAPI

**Files:** Create `apps/api/{apps,serializers,filters,permissions,urls}.py`, `apps/api/views/{collections,members,categories,cards,changelog}.py`. Modify `config/urls.py` (`api/v1/`, `media/` served only when `DEBUG`). Create `openapi-schema.yaml`. Test `tests/test_api_*.py`, `tests/test_schema.py` (copy Fleet's).

**Interfaces:**
- Consumes: Task 8 services (views never write models directly).
- Produces (all JWT; collection routes resolve `slug`; non-member → **404**, member lacking the right → **403**):

| Method & path | Who | Notes |
|---|---|---|
| `GET /collections/` | member / superuser | own collections + role |
| `POST /collections/` | superuser | `{slug, code_prefix, languages, max_level, translations, owner_email}` |
| `GET, PATCH /collections/{slug}/` | read: member; write: owner | |
| `GET, POST /collections/{slug}/members/`, `DELETE …/members/{id}/` | owner (GET: members) | |
| `GET, POST /collections/{slug}/categories/`, `PATCH, DELETE …/{id}/` | read: member; write: owner | |
| `GET /collections/{slug}/cards/` | member | filters `category`, `level`, `validated`, `active`, `archived` (default false), `missing_language=<lang>`, `has_image`, `q` (code/title any lang); page size 50; item = `{id, code, category, level, validated, active, has_image, title_by_lang, languages_complete: {fr: bool,…}, correct_answers, updated_at}` |
| `POST /collections/{slug}/cards/` | member | |
| `GET, PATCH /collections/{slug}/cards/{code}/` | member | full card: translations, answers, image URL |
| `POST, DELETE /collections/{slug}/cards/{code}/image/` | member | multipart `image` |
| `POST /collections/{slug}/cards/{code}/archive/`, `/restore/` | member / owner | |
| `GET /collections/{slug}/changelog/` | member | filters `card`, `actor`, `field`, `since`, `until`; page size 100; item includes `actor_email`, `flashcard_code` |
| `GET /collections/{slug}/cards/{code}/changelog/` | member | |

  `ServiceError` → 400 `{code, detail}`. No write endpoint for the change log (405).
- [ ] **Step 1:** Tests: `test_permission_matrix` (parametrised: stranger 404, moderator 403 on owner routes, owner/superuser 200), `test_removed_moderator_gets_404_next_request`, `test_card_list_filters` (one test per filter), `test_card_list_query_count` (≤ 8 queries for 30 cards — prefetch translations/answers), `test_patch_card_roundtrip`, `test_changelog_readonly` (POST/PUT/DELETE → 405), `test_changelog_hidden_from_other_collections`.
- [ ] **Step 2:** Run → FAIL; implement; `manage.py spectacular --file openapi-schema.yaml --validate`; Run full suite + ruff → PASS. Commit `feat(api): collections, cards and change log endpoints`.

### Task 10: Docs, push, repo settings

- [ ] **Step 1:** `CLAUDE.md` (layout, commands, conventions — Fleet's format) and `README.md` (dev setup, `.env` loading, `create_collection`, env vars). Re-enable nothing deploy-related yet.
- [ ] **Step 2:** Full local run: `pytest -q`, `ruff check .`, `makemigrations --check --dry-run`, schema diff — all clean. Push `main`; check CI is green (`gh run watch`).
- [ ] **Step 3:** Repo settings: vulnerability alerts + automated security fixes (`gh api -X PUT repos/Foxugly/Flashcards_server/vulnerability-alerts` then `/automated-security-fixes`), Dependabot secret `DEPENDABOT_AUTOMERGE_TOKEN` (**ask Renaud for the PAT value — never read it from elsewhere**), branch protection on `main` requiring `test` and `pip-audit` (admins exempt).

---

## Amendment 2026-12-06 — workflow replaces `validated` (spec §4bis)

Supersedes every mention of `validated` above. Error codes `card_not_validated` →
`card_not_publishable`, `validated_needs_correct_answer` → `status_needs_correct_answer`; new
`transition_not_allowed` (403), `status_in_use`, `initial_status_required`.

### Task 5b: Statuses and transitions

**Files:** `apps/collections_app/models.py` (+ `CardStatus`, `StatusTransition`),
`apps/collections_app/workflow.py`, migration. Test `tests/test_workflow_models.py`.

**Interfaces — Produces:**
- `CardStatus(TranslatableModel)`: `collection` FK (`related_name="statuses"`), `key` SlugField(40),
  `sort_order`, `color` CharField(7, `^#[0-9A-Fa-f]{6}$`, default `#64748B`), `is_initial`,
  `allows_active`; translated `name` (80). Constraints: unique (`collection`, `key`); partial
  unique `collection` where `is_initial`.
- `StatusTransition(TranslatableModel)`: `collection` FK (`related_name="transitions"`),
  `from_status`/`to_status` FK CardStatus (CASCADE), `allowed_roles` (`owner`|`owner_moderator`,
  default `owner_moderator`); translated `label` (80, blank). Constraints: unique
  (`from_status`, `to_status`); CHECK from ≠ to.
- `workflow.install_default_workflow(collection) -> None` (statuses + transitions of spec §4bis,
  names in fr/nl/en); `workflow.initial_status(collection) -> CardStatus`;
  `workflow.allowed_transitions(user, card) -> list[StatusTransition]`;
  `workflow.can_take(user, transition) -> bool`.
- `create_collection` command calls `install_default_workflow`.
- Tests: defaults (3 statuses, 4 transitions, exactly one initial, only `validated` allows active,
  names in nl/en), unique initial, from ≠ to, `can_take` matrix (owner/moderator/superuser ×
  `owner`/`owner_moderator`).

### Task 6 (amended)
`Flashcard`: replace `validated` with `status` FK CardStatus (PROTECT) + `status_allows_active`
(bool, synced by services); CHECK `NOT active OR status_allows_active`.

### Task 8 (amended)
- `create_card` puts the card in `initial_status`.
- `transition_card(card, actor, to_key) -> Flashcard` applies spec §4bis rules; `update_card` no
  longer accepts `validated`/`status` (status changes go through `transition_card` only).
- `apps.collections_app.services`: `create_status`, `update_status` (renaming, colour, order,
  `allows_active` — false ⇒ deactivate its active cards, logged), `delete_status`
  (`status_in_use` / `initial_status_required`), `set_initial_status`, `create_transition`,
  `update_transition`, `delete_transition` — owner only, all logged (`object_type="status"`).
- `add_member` revokes the user's refresh tokens (security review).

### Task 9 (amended)
- Owner routes `GET/POST /collections/{slug}/statuses/`, `PATCH/DELETE …/statuses/{key}/`,
  `GET/POST /collections/{slug}/transitions/`, `PATCH/DELETE …/transitions/{id}/` (GET: members).
- `POST /collections/{slug}/cards/{code}/transition/` `{to: <key>}`.
- Card list filter `status=<key>` **repeatable** (`?status=draft&status=to_validate`, OR; user request 2026-12-06: checkbox list in the SPA); card payload `status: {key, name, color}` and
  `available_transitions: [{id, to, label}]` for the caller.
- Collection routes require `token_has_mfa` when `mfa_required(user)` → 403 `mfa_required`.

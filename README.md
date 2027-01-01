# Flashcards_server

API of **Flashcards**: multilingual flashcard collections (FR / NL / EN), edited by an owner and
moderators per collection, with a configurable review workflow and an append-only change log.
The SPA lives in [Flashcards_frontend](https://github.com/Foxugly/Flashcards_frontend).

## Local setup (Windows, Python 3.14)

```powershell
py -3.14 -m venv .venv
.venv\Scripts\pip install --require-hashes --no-deps -r requirements.txt
.venv\Scripts\pip install -r requirements-dev.txt
$env:STATE = "DEV"
.venv\Scripts\python manage.py migrate
.venv\Scripts\python manage.py createsuperuser
.venv\Scripts\python manage.py runserver
```

Nothing loads `.env` automatically: export the variables you need (see `.env.example`).
Without `DB_ENGINE` the API uses SQLite; without `REDIS_URL` (DEV only) a local-memory cache.

## Concepts

- **Collection** — languages (first = reference), code prefix (`WP` → `WP-001`), max level.
- **Members** — one owner, moderators; TOTP is mandatory for them and for the superadmin.
- **Workflow** — per-collection statuses (default Draft → To validate → Validated) and
  transitions, each open to the owner only or to owner + moderators. Only statuses that allow it
  let a card be **active**; such a card needs at least one correct answer.
- **Change log** — one row per changed field, readable by members, never modifiable.

## Illustrations

The card editor generates, retouches and picks card images with OpenAI or Gemini (`IMAGE_AI_PROVIDER`). They can
also be made with Claude Code: [docs/illustrations-nano-banana.md](docs/illustrations-nano-banana.md).

## API

OpenAPI: `openapi-schema.yaml` (regenerate with
`manage.py spectacular --file openapi-schema.yaml --validate`). Main routes:

| Route | |
|---|---|
| `POST /api/v1/auth/login/`, `mfa/…`, `refresh/`, `logout/`, `me/` | JWT + TOTP |
| `POST /api/v1/auth/register/`, `confirm/`, `resend/`, `password/reset/…` | accounts |
| `/api/v1/collections/` | list (mine) / create (superadmin) |
| `/api/v1/collections/<slug>/{members,categories,statuses,transitions}/` | owner settings |
| `/api/v1/collections/<slug>/cards/` | list (filters: `status` repeatable, `category`, `level`, `active`, `archived`, `missing_language`, `has_image`, `q`) / create |
| `/api/v1/collections/<slug>/cards/<code>/{,transition/,image/,archive/,restore/,changelog/}` | card |
| `/api/v1/collections/<slug>/changelog/` | change log (read-only) |

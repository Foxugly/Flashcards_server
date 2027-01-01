from __future__ import annotations

import os
import secrets
from datetime import timedelta
from pathlib import Path

import corsheaders.defaults
from django.core.exceptions import ImproperlyConfigured

BASE_DIR = Path(__file__).resolve().parent.parent


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def _env_bool(name: str, default: bool) -> bool:
    raw = _env(name)
    if not raw:
        return default
    return raw.lower() in {"1", "true", "yes", "on"}


def _env_list(name: str, default: str = "") -> list[str]:
    return [item.strip() for item in _env(name, default).split(",") if item.strip()]


def _read_release(base_dir: Path) -> str:
    """Deployed version: the `RELEASE` file CI writes into the bundle, else `dev`."""
    try:
        return (base_dir / "RELEASE").read_text(encoding="utf-8").strip() or "dev"
    except OSError:
        return "dev"


#: Version shown by `/health/` and the default Sentry release.
RELEASE = _read_release(BASE_DIR)

#: Fleet env selector (OPERATIONS.md §3.14): `PROD` or `DEV`, no default. A
#: prod box whose env failed to load must refuse to start, not boot in DEV
#: with DEBUG on.
STATE = _env("STATE").upper()
if STATE not in {"DEV", "PROD"}:
    raise ImproperlyConfigured("STATE must be set to DEV or PROD")
# DEBUG can only ever be on in DEV: DEBUG=true next to STATE=PROD is ignored.
DEBUG = STATE == "DEV" and _env_bool("DEBUG", True)

SECRET_KEY = _env("SECRET_KEY")
if not SECRET_KEY:
    if STATE == "PROD":
        raise ImproperlyConfigured("SECRET_KEY must be set when STATE=PROD")
    # DEV only: a random key per process, never a constant anyone could read
    # in the repo and use to forge JWTs. Set SECRET_KEY in a dev `.env` to keep
    # sessions and enrolled TOTP secrets across restarts.
    SECRET_KEY = secrets.token_urlsafe(50)

if STATE == "PROD":
    ALLOWED_HOSTS = _env_list("ALLOWED_HOSTS")
    if not ALLOWED_HOSTS:
        raise ImproperlyConfigured("ALLOWED_HOSTS must be set when STATE=PROD")
else:
    ALLOWED_HOSTS = _env_list("ALLOWED_HOSTS", "127.0.0.1,localhost,testserver")
CSRF_TRUSTED_ORIGINS = _env_list("CSRF_TRUSTED_ORIGINS")

INSTALLED_APPS = [
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "corsheaders",
    "rest_framework",
    "drf_spectacular",
    "rest_framework_simplejwt.token_blacklist",
    "parler",
    "apps.accounts",
    "apps.api_auth",
    "apps.collections_app",
    "apps.cards",
    "apps.audit",
    "apps.api",
    "apps.ai",
    "apps.references",
    "apps.illustrations",
    "apps.play",
]

AUTH_USER_MODEL = "accounts.User"

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "corsheaders.middleware.CorsMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    }
]

# Database: fleet DB_* convention (OPERATIONS.md §3.13). No DB_ENGINE means
# SQLite, the local development path.
_db_engine = _env("DB_ENGINE").lower()
if _db_engine in {"postgresql", "postgres"}:
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": _env("DB_NAME", "flashcards"),
            "USER": _env("DB_USER", "flashcards"),
            "PASSWORD": os.environ.get("DB_PASSWORD", ""),
            "HOST": _env("DB_HOST", "127.0.0.1"),
            "PORT": _env("DB_PORT", "5432"),
            # 0 by default: only the gunicorn unit sets DB_CONN_MAX_AGE.
            "CONN_MAX_AGE": int(_env("DB_CONN_MAX_AGE", "0")),
        }
    }
else:
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": str(BASE_DIR / "db.sqlite3"),
        }
    }

AUTH_PASSWORD_VALIDATORS = [
    {
        "NAME": "django.contrib.auth.password_validation."
        "UserAttributeSimilarityValidator"
    },
    {
        "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
        "OPTIONS": {"min_length": 12},
    },
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "fr"
#: Content and UI languages (spec §7). A collection uses a subset of these.
LANGUAGES = [("fr", "Français"), ("nl", "Nederlands"), ("en", "English")]
LOCALE_PATHS = [BASE_DIR / "locale"]
PARLER_DEFAULT_LANGUAGE_CODE = "fr"
PARLER_LANGUAGES = {
    None: tuple({"code": code} for code, _ in LANGUAGES),
    "default": {"fallbacks": ["fr"], "hide_untranslated": False},
}
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

STATIC_URL = "/static/"
STATIC_ROOT = str(BASE_DIR / "staticfiles")

# Uploaded card images. nginx serves MEDIA_URL in prod; Django only in DEBUG.
MEDIA_URL = "/media/"
MEDIA_ROOT = _env("MEDIA_ROOT", str(BASE_DIR / "media"))
#: Card image limits (spec §8).
FLASHCARDS_IMAGE_MAX_BYTES = 5 * 1024 * 1024
# Fleet rule: no "other" bits. nginx reads /media/ through the www-data group: the
# media dir is setgid www-data and the kernel passes setgid + group to every new
# subdirectory. Directories are therefore NOT chmodded (None): a chmod to 0o750 drops
# setgid (prod 2026-12-06: 403 on every image), and 0o2750 is refused by the unit's
# RestrictSUIDSGID. Their mode comes from the umask (unit and helper: UMask=0027 → 750).
FILE_UPLOAD_PERMISSIONS = 0o640
FILE_UPLOAD_DIRECTORY_PERMISSIONS = None
FLASHCARDS_IMAGE_MAX_PIXELS = 40_000_000
# Django refuses bigger uploads in memory before our own check runs.
DATA_UPLOAD_MAX_MEMORY_SIZE = 6 * 1024 * 1024
FILE_UPLOAD_MAX_MEMORY_SIZE = 6 * 1024 * 1024

#: Base URL of the SPA, used in confirmation and reset links.
FRONTEND_URL = _env("FRONTEND_URL", "http://localhost:4200").rstrip("/")

# Transactional mail (OPERATIONS.md §3.17): Microsoft Graph in prod.
# Django 6.1 `MAILERS` (EMAIL_BACKEND is deprecated); the env var keeps its name.
_email_backend = _env("EMAIL_BACKEND", "django.core.mail.backends.console.EmailBackend")
MAILERS = {"default": {"BACKEND": _email_backend}}
if STATE == "PROD" and _email_backend.endswith("console.EmailBackend"):
    raise ImproperlyConfigured(
        "EMAIL_BACKEND cannot be the console backend when STATE=PROD"
    )
DEFAULT_FROM_EMAIL = _env("DEFAULT_FROM_EMAIL", "no-reply@foxugly.com")
GRAPH_TENANT_ID = _env("GRAPH_TENANT_ID")
GRAPH_CLIENT_ID = _env("GRAPH_CLIENT_ID")
GRAPH_CLIENT_SECRET = _env("GRAPH_CLIENT_SECRET")
GRAPH_SENDER = _env("GRAPH_SENDER", DEFAULT_FROM_EMAIL)
#: Cloudflare Turnstile secret (register / password reset / resend). Empty = off.
TURNSTILE_SECRET_KEY = _env("TURNSTILE_SECRET_KEY")
#: Send account mails on a background thread (no timing hint about accounts).
FLASHCARDS_MAIL_ASYNC = _env_bool("FLASHCARDS_MAIL_ASYNC", True)

# Claude (card translation). No key = the feature answers 503 ai_not_configured.
ANTHROPIC_API_KEY = _env("ANTHROPIC_API_KEY")
ANTHROPIC_MODEL = _env("ANTHROPIC_MODEL", "claude-opus-5-5")
ANTHROPIC_EFFORT = _env("ANTHROPIC_EFFORT", "medium")
# One attempt, no retry: it must end well before gunicorn / nginx (60 s).
ANTHROPIC_TIMEOUT_SECONDS = float(_env("ANTHROPIC_TIMEOUT_SECONDS", "40"))
ANTHROPIC_BACKGROUND_TIMEOUT_SECONDS = float(
    _env("ANTHROPIC_BACKGROUND_TIMEOUT_SECONDS", "300")
)
# Card illustrations, always on a background thread: "gemini" (« Nano Banana ») or
# "openai"; then Gemini, when it has a key, draws what OpenAI cannot (`apps/ai/images`).
# No key = 503 image_ai_not_configured; the gallery itself still works.
IMAGE_AI_PROVIDER = _env("IMAGE_AI_PROVIDER", "gemini")
if IMAGE_AI_PROVIDER not in ("gemini", "openai"):
    raise ImproperlyConfigured("IMAGE_AI_PROVIDER is gemini or openai")
OPENAI_API_KEY = _env("OPENAI_API_KEY")
OPENAI_IMAGE_MODEL = _env("OPENAI_IMAGE_MODEL", "gpt-image-2.6-sunburst")
OPENAI_IMAGE_SIZE = _env("OPENAI_IMAGE_SIZE", "2048x1152")
OPENAI_IMAGE_QUALITY = _env("OPENAI_IMAGE_QUALITY", "high")
OPENAI_IMAGE_TIMEOUT_SECONDS = float(_env("OPENAI_IMAGE_TIMEOUT_SECONDS", "150"))
GEMINI_API_KEY = _env("GEMINI_API_KEY")
GEMINI_IMAGE_MODEL = _env("GEMINI_IMAGE_MODEL", "gemini-nano-banana-3")
GEMINI_IMAGE_SIZE = _env("GEMINI_IMAGE_SIZE", "2K")
#: Measured on the first 41 images, Claude's checks included (dollars per card): drawn
#: once, or twice when the check finds an error. Shown before a batch starts.
ILLUSTRATION_COST_USD = [
    float(v) for v in _env("ILLUSTRATION_COST_USD", "0.18,0.31").split(",")
]
GEMINI_TIMEOUT_SECONDS = float(_env("GEMINI_TIMEOUT_SECONDS", "180"))
#: Document conversion, card checks and illustrations run on a background thread
#: (off in tests).
FLASHCARDS_AI_ASYNC = _env_bool("FLASHCARDS_AI_ASYNC", True)

# Redis db 13 is Flashcards' (OPERATIONS.md §3.4): cache + throttle counters only.
REDIS_URL = _env("REDIS_URL", "redis://127.0.0.1:6379/13")

# Cache = DRF throttle counters. LocMem is per process and emptied by every
# restart (FABRIC-3): a deploy or a second worker would reset the login/MFA
# limits. With an explicit REDIS_URL they are shared and survive restarts; the
# prefix keeps the keys apart from other apps'. Required in PROD; no REDIS_URL
# (tests, local dev without Redis): LocMem.
if not _env("REDIS_URL") and STATE == "PROD":
    raise ImproperlyConfigured(
        "REDIS_URL must be set when STATE=PROD (shared throttle cache)"
    )
if _env("REDIS_URL"):
    CACHES = {
        "default": {
            "BACKEND": "django.core.cache.backends.redis.RedisCache",
            "LOCATION": REDIS_URL,
            "KEY_PREFIX": "flashcards-cache",
        }
    }
else:
    CACHES = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}
REST_FRAMEWORK = {
    # SimpleJWT only: a short-lived access token kept in the SPA's memory, the
    # refresh token in an HttpOnly cookie (apps/api_auth/refresh_cookie.py). No
    # SessionAuthentication, so CSRF never applies to the API.
    "DEFAULT_AUTHENTICATION_CLASSES": [
        "rest_framework_simplejwt.authentication.JWTAuthentication",
    ],
    "DEFAULT_PERMISSION_CLASSES": [
        "rest_framework.permissions.IsAuthenticated",
    ],
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",
    # Every error body is `{code, detail}` (ServiceError included).
    "EXCEPTION_HANDLER": "apps.api.exceptions.exception_handler",
    "DEFAULT_RENDERER_CLASSES": [
        "rest_framework.renderers.JSONRenderer",
    ],
    "DEFAULT_THROTTLE_CLASSES": [
        "rest_framework.throttling.AnonRateThrottle",
        "rest_framework.throttling.UserRateThrottle",
    ],
    "DEFAULT_THROTTLE_RATES": {
        "anon": _env("THROTTLE_ANON", "60/min"),
        "user": _env("THROTTLE_USER", "300/min"),
        "play": _env("THROTTLE_PLAY", "600/min"),
        "play_report": _env("THROTTLE_PLAY_REPORT", "30/hour"),
        "login": _env("THROTTLE_LOGIN", "10/hour"),
        # Per username, only FAILED password steps count (FLEET-7).
        "login_username": _env("THROTTLE_LOGIN_USERNAME", "20/hour"),
        # TOTP: a 6-digit code is guessable, so verify/confirm are bounded per
        # client IP AND per account (the one the mfa_token names).
        "mfa": _env("THROTTLE_MFA", "5/min"),
        "mfa_user": _env("THROTTLE_MFA_USER", "5/min"),
        "register": _env("THROTTLE_REGISTER", "10/hour"),
        "email": _env("THROTTLE_EMAIL", "5/hour"),
        "deactivate": _env("THROTTLE_DEACTIVATE", "5/hour"),
        # Claude calls cost money: per user.
        "ai_translate": _env("THROTTLE_AI_TRANSLATE", "60/hour"),
        "ai_convert": _env("THROTTLE_AI_CONVERT", "10/hour"),
        "ai_check": _env("THROTTLE_AI_CHECK", "30/hour"),
        "ai_image": _env("THROTTLE_AI_IMAGE", "30/hour"),
        "ai_assist": _env("THROTTLE_AI_ASSIST", "40/hour"),
    },
    # nginx is the single reverse proxy: trust only the last X-Forwarded-For
    # entry, never what the client put there itself.
    "NUM_PROXIES": 1,
}

SPECTACULAR_SETTINGS = {
    "TITLE": "Flashcards API",
    "VERSION": "1.0.0",
    "SERVE_INCLUDE_SCHEMA": False,
    # The schema reveals the API surface: same JWT as everything else.
    "SERVE_PERMISSIONS": ["rest_framework.permissions.IsAuthenticated"],
    "SERVE_AUTHENTICATION": [
        "rest_framework_simplejwt.authentication.JWTAuthentication"
    ],
    "ENUM_NAME_OVERRIDES": {
        "DocumentStateEnum": "apps.references.models.ReferenceDocument.STATES",
        "CheckRunStateEnum": "apps.references.models.CheckRun.STATES",
        "CardImageStateEnum": "apps.illustrations.models.CardImage.STATES",
    },
}

SIMPLE_JWT = {
    "ACCESS_TOKEN_LIFETIME": timedelta(minutes=int(_env("JWT_ACCESS_MINUTES", "15"))),
    # Sliding window: every refresh rotates the token and blacklists the old one.
    "REFRESH_TOKEN_LIFETIME": timedelta(days=int(_env("JWT_REFRESH_DAYS", "7"))),
    "ROTATE_REFRESH_TOKENS": True,
    "BLACKLIST_AFTER_ROTATION": True,
    "UPDATE_LAST_LOGIN": True,
    "AUTH_HEADER_TYPES": ("Bearer",),
}

# Origins allowed to use the cookie mode (checked server-side on `Origin`).
if STATE == "PROD":
    CORS_ALLOWED_ORIGINS = _env_list("CORS_ALLOWED_ORIGINS")
    if not CORS_ALLOWED_ORIGINS:
        raise ImproperlyConfigured("CORS_ALLOWED_ORIGINS must be set when STATE=PROD")
else:
    CORS_ALLOWED_ORIGINS = _env_list(
        "CORS_ALLOWED_ORIGINS", "http://127.0.0.1:4200,http://localhost:4200"
    )
if "*" in CORS_ALLOWED_ORIGINS:
    raise ImproperlyConfigured("CORS_ALLOWED_ORIGINS must list explicit origins")
# The SPA sends the HttpOnly refresh cookie and the cookie-mode opt-in header.
CORS_ALLOW_CREDENTIALS = True
CORS_ALLOW_HEADERS = (*corsheaders.defaults.default_headers, "x-auth-mode")

# HttpOnly refresh cookie (web SPA only, opt-in via `X-Auth-Mode: cookie`).
AUTH_REFRESH_COOKIE_NAME = _env("AUTH_REFRESH_COOKIE_NAME", "flashcards_refresh")
AUTH_REFRESH_COOKIE_PATH = "/api/v1/auth/"
AUTH_REFRESH_COOKIE_SECURE = _env_bool("AUTH_REFRESH_COOKIE_SECURE", True)

# Mandatory TOTP second factor. Secrets are encrypted at rest with Fernet; the
# key is derived (HKDF-SHA256) from FLASHCARDS_MFA_ENCRYPTION_KEY when set, else from
# SECRET_KEY. Changing the source key makes enrolled secrets unreadable: run
# `reset_mfa` for the user, who then re-enrolls at the next sign-in.
FLASHCARDS_MFA_ENCRYPTION_KEY = _env("FLASHCARDS_MFA_ENCRYPTION_KEY")
#: Lifetime of the `mfa_token` handed out by the password step.
FLASHCARDS_MFA_TOKEN_TTL_SECONDS = 300
#: Wrong codes are counted on `MfaDevice` (reset by a success): every N-th one
#: spends the `mfa_token`, the threshold locks the factor for
#: FLASHCARDS_MFA_LOCKOUT_SECONDS (`manage.py reset_mfa <user>` lifts it at once).
FLASHCARDS_MFA_MAX_FAILURES_PER_TOKEN = 3
FLASHCARDS_MFA_LOCKOUT_THRESHOLD = 10
FLASHCARDS_MFA_LOCKOUT_SECONDS = int(
    _env("FLASHCARDS_MFA_LOCKOUT_SECONDS", str(24 * 3600))
)
FLASHCARDS_MFA_ISSUER = "Flashcards"

if not DEBUG:
    SECURE_SSL_REDIRECT = True
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    # HSTS is sent by nginx only (OPERATIONS.md §3.25).
    SECURE_HSTS_SECONDS = 0
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SECURE_CONTENT_TYPE_NOSNIFF = True
    SECURE_REFERRER_POLICY = "strict-origin-when-cross-origin"
    X_FRAME_OPTIONS = "DENY"

LOG_LEVEL = _env("LOG_LEVEL", "INFO").upper()
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "flashcards": {"format": "%(asctime)s %(levelname)-8s %(name)s: %(message)s"},
    },
    "handlers": {
        "console": {"class": "logging.StreamHandler", "formatter": "flashcards"}
    },
    "root": {"handlers": ["console"], "level": "WARNING"},
    "loggers": {
        "apps": {"handlers": ["console"], "level": LOG_LEVEL, "propagate": False},
    },
}

# Sentry (OPERATIONS.md §3.8): reports only in PROD, or with SENTRY_ENABLE for a
# deliberate local test, so a DSN in a dev `.env` cannot pollute production.
SENTRY_DSN = _env("SENTRY_DSN")
if SENTRY_DSN and (STATE == "PROD" or _env_bool("SENTRY_ENABLE", False)):
    from config.sentry import init_sentry

    init_sentry(
        dsn=SENTRY_DSN,
        environment=_env("SENTRY_ENVIRONMENT", STATE),
        release=_env("SENTRY_RELEASE") or RELEASE,
        traces_sample_rate=float(_env("SENTRY_TRACES_SAMPLE_RATE", "0")),
    )

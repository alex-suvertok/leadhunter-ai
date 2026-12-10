"""Base Django settings for LeadHunter AI."""

from __future__ import annotations

import os
from pathlib import Path

import environ
from django.core.exceptions import ImproperlyConfigured

BASE_DIR = Path(__file__).resolve().parent.parent.parent

env = environ.Env(
    DEBUG=(bool, False),
    ALLOWED_HOSTS=(list, []),
    LANGUAGE_CODE=(str, "en-us"),
    TIME_ZONE=(str, "Europe/Kyiv"),
)

# Read optional .env file for local/non-docker runs.
ENV_FILE = BASE_DIR / ".env"
if ENV_FILE.exists():
    environ.Env.read_env(ENV_FILE)


def get_env(name: str, default: object = environ.Env.NOTSET) -> object:
    """Return an environment variable or raise a clear configuration error."""
    try:
        return env(name, default=default)
    except environ.ImproperlyConfigured as exc:
        raise ImproperlyConfigured(
            f"Missing required environment variable: {name}"
        ) from exc


DEBUG = bool(get_env("DEBUG", default=False))
SECRET_KEY = str(get_env("SECRET_KEY", default=""))

if not SECRET_KEY:
    # Allow a convenient default only for local development.
    settings_module = os.environ.get("DJANGO_SETTINGS_MODULE", "")
    if DEBUG or settings_module.endswith(".development"):
        SECRET_KEY = "django-insecure-dev-only-change-me"
    else:
        raise ImproperlyConfigured(
            "Missing required environment variable: SECRET_KEY"
        )

raw_allowed_hosts = get_env("ALLOWED_HOSTS", default=[])
if isinstance(raw_allowed_hosts, str):
    ALLOWED_HOSTS = [host.strip() for host in raw_allowed_hosts.split(",") if host.strip()]
else:
    ALLOWED_HOSTS = list(raw_allowed_hosts)

if not DEBUG and not ALLOWED_HOSTS:
    # Safe default for local containerized development; production should set explicitly.
    ALLOWED_HOSTS = ["localhost", "127.0.0.1"]


INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "rest_framework",
    "rest_framework.authtoken",
    "apps.companies",
    "apps.leads",
    "apps.automation",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"


DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": get_env("POSTGRES_DB", default="leadhunter"),
        "USER": get_env("POSTGRES_USER", default="leadhunter"),
        "PASSWORD": get_env("POSTGRES_PASSWORD", default="leadhunter"),
        "HOST": get_env("POSTGRES_HOST", default="db"),
        "PORT": get_env("POSTGRES_PORT", default="5432"),
    }
}


AUTH_PASSWORD_VALIDATORS = [
    {
        "NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.CommonPasswordValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.NumericPasswordValidator",
    },
]


LANGUAGE_CODE = str(get_env("LANGUAGE_CODE", default="en-us"))
TIME_ZONE = str(get_env("TIME_ZONE", default="Europe/Kyiv"))
USE_I18N = True
USE_TZ = True


STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STORAGES = {
    "default": {
        "BACKEND": "django.core.files.storage.FileSystemStorage",
    },
    "staticfiles": {
        "BACKEND": "whitenoise.storage.CompressedStaticFilesStorage",
    },
}

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"


# Discovery / SerpApi
SERPAPI_API_KEY = str(get_env("SERPAPI_API_KEY", default=""))
SERPAPI_REQUEST_BUDGET = int(get_env("SERPAPI_REQUEST_BUDGET", default=5))
SERPAPI_REQUEST_BUDGET_HARD_MAX = int(get_env("SERPAPI_REQUEST_BUDGET_HARD_MAX", default=5))


REST_FRAMEWORK = {
    "DEFAULT_RENDERER_CLASSES": [
        "rest_framework.renderers.JSONRenderer",
    ],
    "DEFAULT_PARSER_CLASSES": [
        "rest_framework.parsers.JSONParser",
    ],
    "DEFAULT_PAGINATION_CLASS": "rest_framework.pagination.PageNumberPagination",
    "PAGE_SIZE": 20,
}


LOG_LEVEL = str(get_env("LOG_LEVEL", default="INFO")).upper()
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "standard": {
            "format": "%(asctime)s %(levelname)s [%(name)s] %(message)s",
        },
    },
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "formatter": "standard",
        },
    },
    "root": {
        "handlers": ["console"],
        "level": LOG_LEVEL,
    },
    "loggers": {
        "django": {
            "handlers": ["console"],
            "level": LOG_LEVEL,
            "propagate": False,
        },
        "django.request": {
            "handlers": ["console"],
            "level": "WARNING",
            "propagate": False,
        },
    },
}

# AI Qualification / Gemini
GEMINI_API_KEY = str(get_env("GEMINI_API_KEY", default=""))
GEMINI_MODEL = str(get_env("GEMINI_MODEL", default=""))
_raw_gemini_timeout = get_env("GEMINI_TIMEOUT_SECONDS", default="120")
try:
    GEMINI_TIMEOUT_SECONDS = float(_raw_gemini_timeout)
except (TypeError, ValueError) as exc:
    raise ImproperlyConfigured(
        "GEMINI_TIMEOUT_SECONDS must be a positive number (seconds), "
        f"got: {_raw_gemini_timeout!r}"
    ) from exc
if GEMINI_TIMEOUT_SECONDS <= 0:
    raise ImproperlyConfigured(
        "GEMINI_TIMEOUT_SECONDS must be a positive number (seconds), "
        f"got: {_raw_gemini_timeout!r}"
    )

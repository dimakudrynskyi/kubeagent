"""Django settings — everything from the environment (docker compose injects ../.env)."""

from __future__ import annotations

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
REPO_APP_DIR = BASE_DIR.parent  # app/

SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY", "dev-only-insecure-key-change-me")
DEBUG = os.environ.get("DJANGO_DEBUG", "0") == "1"
ALLOWED_HOSTS = [
    h for h in os.environ.get("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1,web,testserver").split(",") if h
]
CSRF_TRUSTED_ORIGINS = [
    o
    for o in os.environ.get(
        "DJANGO_CSRF_TRUSTED_ORIGINS", "http://localhost:5173,http://localhost:8000"
    ).split(",")
    if o
]
CORS_ALLOWED_ORIGINS = CSRF_TRUSTED_ORIGINS
CORS_ALLOW_CREDENTIALS = True

INSTALLED_APPS = [
    "daphne",
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "rest_framework",
    "rest_framework.authtoken",
    "django_filters",
    "corsheaders",
    "channels",
    "apps.accounts",
    "apps.configs",
    "apps.incidents",
    "apps.cluster",
    "apps.control",
]

MIDDLEWARE = [
    "corsheaders.middleware.CorsMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "control.urls"
ASGI_APPLICATION = "control.asgi.application"
WSGI_APPLICATION = "control.wsgi.application"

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
            ]
        },
    }
]

_db_url = os.environ.get("DATABASE_URL")
if _db_url and _db_url.startswith("postgres"):
    # postgres://user:pass@host:port/name
    from urllib.parse import urlparse

    u = urlparse(_db_url)
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": u.path.lstrip("/"),
            "USER": u.username,
            "PASSWORD": u.password,
            "HOST": u.hostname,
            "PORT": u.port or 5432,
        }
    }
else:
    DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": str(BASE_DIR / "dev.sqlite3")}}

REDIS_URL = os.environ.get("REDIS_URL", "redis://localhost:6379/0")
CHANNEL_LAYERS = {
    "default": (
        {"BACKEND": "channels_redis.core.RedisChannelLayer", "CONFIG": {"hosts": [REDIS_URL]}}
        if os.environ.get("CHANNEL_LAYER", "redis") == "redis"
        else {"BACKEND": "channels.layers.InMemoryChannelLayer"}
    )
}

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator", "OPTIONS": {"min_length": 10}},
]

LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {
        # Manifest storage needs `collectstatic` (done in the container image); plain storage for dev/tests.
        "BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage"
        if os.environ.get("DJANGO_COLLECTSTATIC") == "1"
        else "django.contrib.staticfiles.storage.StaticFilesStorage"
    },
}
WHITENOISE_AUTOREFRESH = DEBUG
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": [
        "rest_framework.authentication.SessionAuthentication",
        "rest_framework.authentication.TokenAuthentication",
    ],
    "DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.IsAuthenticated"],
    "DEFAULT_FILTER_BACKENDS": [
        "django_filters.rest_framework.DjangoFilterBackend",
        "rest_framework.filters.OrderingFilter",
    ],
    "DEFAULT_PAGINATION_CLASS": "rest_framework.pagination.PageNumberPagination",
    "PAGE_SIZE": 50,
}

# ---- stand access (read through rcagent_core clients) ------------------------------------------
RESULTS_DIR = Path(os.environ.get("RESULTS_DIR", REPO_APP_DIR.parent / "results"))
CONFIGS_DIR = Path(os.environ.get("CONFIGS_DIR", REPO_APP_DIR / "configs"))
PROMETHEUS_URL = os.environ.get("PROMETHEUS_URL", "http://localhost:9090")
JAEGER_URL = os.environ.get("JAEGER_URL", "http://localhost:16686")
INGRESS_USER = os.environ.get("INGRESS_USER")
INGRESS_PASSWORD = os.environ.get("INGRESS_PASSWORD")
KUBECONFIG_VIEWER = os.environ.get(
    "KUBECONFIG_VIEWER", str(REPO_APP_DIR / "infra/kubeconfigs/viewer.kubeconfig")
)
CLUSTER_OVERVIEW_CACHE_SECONDS = 5
CLUSTER_SOURCE = os.environ.get("CLUSTER_SOURCE", "live")  # live | fixture (synthetic data, see ADR-028)
CLUSTER_FIXTURES_DIR = Path(os.environ.get("CLUSTER_FIXTURES_DIR", REPO_APP_DIR / "web/fixtures"))

# ---- Stage 3 services (control app proxies; tokens never leave the server) ---------------------
ACTUATOR_URL = os.environ.get("ACTUATOR_URL", "http://localhost:8011")
BRAIN_URL = os.environ.get("BRAIN_URL", "http://localhost:8012")
RUNNER_URL = os.environ.get("RUNNER_URL", "http://localhost:8013")
# Scoped read token of the actuator (GET /actions*, GET/POST /kill-switch). Deliberately no fallback
# to ACTUATOR_TOKEN: the control plane must never hold the token that executes actions.
ACTUATOR_READ_TOKEN = os.environ.get("ACTUATOR_READ_TOKEN", "")
BRAIN_TOKEN = os.environ.get("BRAIN_TOKEN", "")
RUNNER_TOKEN = os.environ.get("RUNNER_TOKEN", "")
APPROVAL_TTL_SECONDS = int(os.environ.get("APPROVAL_TTL_SECONDS", "600"))

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"console": {"class": "logging.StreamHandler"}},
    "root": {"handlers": ["console"], "level": os.environ.get("DJANGO_LOG_LEVEL", "INFO")},
}

import os
import sys
from pathlib import Path
from datetime import timedelta
from dotenv import load_dotenv

load_dotenv()

BASE_DIR = Path(__file__).resolve().parent.parent

SECRET_KEY = os.getenv('SECRET_KEY', 'django-insecure-dev-key-change-in-production')
DEBUG = os.getenv('DEBUG', 'True') == 'True'
ALLOWED_HOSTS = os.getenv('ALLOWED_HOSTS', 'localhost,127.0.0.1').split(',')
# Nginx terminates TLS and sets X-Forwarded-Proto; without this, absolute URLs
# (e.g. avatar image URLs in API responses) come out as http:// on the https site.
SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')

INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'rest_framework',
    'corsheaders',
    # Required by simplejwt for ROTATE_REFRESH_TOKENS (it records each issued
    # refresh token); see SIMPLE_JWT below.
    'rest_framework_simplejwt.token_blacklist',
    'household',
]

MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    'corsheaders.middleware.CorsMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.locale.LocaleMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
    'household.middleware.HouseholdTimezoneMiddleware',
]

ROOT_URLCONF = 'config.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [BASE_DIR / 'templates'],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.debug',
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
            ],
        },
    },
]

WSGI_APPLICATION = 'config.wsgi.application'

DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.sqlite3',
        'NAME': BASE_DIR / 'db.sqlite3',
    }
}

AUTH_PASSWORD_VALIDATORS = [
    {'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator'},
    {'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator'},
    {'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator'},
    {'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator'},
]

LANGUAGE_CODE = 'de'
LANGUAGES = [
    ('de', 'Deutsch'),
    ('en', 'English'),
]
LOCALE_PATHS = [BASE_DIR / 'locale']
TIME_ZONE = 'Europe/Berlin'
USE_I18N = True
USE_TZ = True

STATIC_URL = '/static/'
STATIC_ROOT = BASE_DIR / 'staticfiles'
MEDIA_URL = '/media/'
MEDIA_ROOT = BASE_DIR / 'media'

DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'

# Multi-photo recipe import sends a few resized-but-still-sizeable images as
# base64 JSON -- comfortably over Django's 2.5MB default. Nginx's own 1MB
# default sits in front of Gunicorn and needs bumping too (see DEPLOYMENT.md
# "Recipe import setup") -- this alone isn't enough on the deployed Pi.
DATA_UPLOAD_MAX_MEMORY_SIZE = 20 * 1024 * 1024

# REST Framework Configuration
REST_FRAMEWORK = {
    'DEFAULT_AUTHENTICATION_CLASSES': [
        'rest_framework_simplejwt.authentication.JWTAuthentication',
    ],
    'DEFAULT_PERMISSION_CLASSES': [
        'rest_framework.permissions.IsAuthenticated',
    ],
    'DEFAULT_PAGINATION_CLASS': 'rest_framework.pagination.PageNumberPagination',
    'PAGE_SIZE': 100,
}

# JWT Configuration
SIMPLE_JWT = {
    'ACCESS_TOKEN_LIFETIME': timedelta(hours=1),
    # "Stay logged in": the frontend swaps the refresh token for a fresh access
    # token whenever the old one expires, and every refresh also issues a new
    # refresh token (rotation) -- so a session only ends after 180 days without
    # opening the app, not after a fixed date.
    'REFRESH_TOKEN_LIFETIME': timedelta(days=180),
    'ROTATE_REFRESH_TOKENS': True,
    # The superseded refresh token is deliberately NOT blacklisted: two tabs (or
    # the browser and the home-screen app) can refresh at the same moment, and
    # blacklisting would log the loser out.
    'BLACKLIST_AFTER_ROTATION': False,
    'ALGORITHM': 'HS256',
    'SIGNING_KEY': SECRET_KEY,
}

# CORS Configuration
CORS_ALLOWED_ORIGINS = os.getenv('CORS_ALLOWED_ORIGINS', 'http://localhost:3000').split(',')
CORS_ALLOW_CREDENTIALS = True

# Email (notifications) -- plain SMTP, sent by the send_notifications management
# command via cron. Falls back to Django's console backend so it degrades to
# printing emails to the terminal instead of erroring when unconfigured (e.g. dev).
if os.getenv('EMAIL_HOST'):
    EMAIL_BACKEND = 'django.core.mail.backends.smtp.EmailBackend'
    EMAIL_HOST = os.getenv('EMAIL_HOST')
    EMAIL_PORT = int(os.getenv('EMAIL_PORT', '587'))
    EMAIL_HOST_USER = os.getenv('EMAIL_HOST_USER', '')
    EMAIL_HOST_PASSWORD = os.getenv('EMAIL_HOST_PASSWORD', '')
    EMAIL_USE_TLS = os.getenv('EMAIL_USE_TLS', 'True') == 'True'
else:
    EMAIL_BACKEND = 'django.core.mail.backends.console.EmailBackend'
DEFAULT_FROM_EMAIL = os.getenv('DEFAULT_FROM_EMAIL', 'husehold@localhost')

# Web Push (notifications) -- generate a key pair once with
# `python manage.py generate_vapid_keys` and keep it stable afterwards;
# regenerating invalidates every browser's existing push subscription.
VAPID_PUBLIC_KEY = os.getenv('VAPID_PUBLIC_KEY', '')
VAPID_PRIVATE_KEY = os.getenv('VAPID_PRIVATE_KEY', '')
VAPID_ADMIN_EMAIL = os.getenv('VAPID_ADMIN_EMAIL', 'admin@localhost')

# Google Calendar (one-way, read-only sync) -- from a Google Cloud OAuth
# client (Web application type); see household/services/google_calendar.py.
# The redirect URI is derived per-request (request.build_absolute_uri), so
# both the dev and prod hosts just need to be registered in Google Cloud
# Console as separate authorized redirect URIs -- no separate env var here.
GOOGLE_CLIENT_ID = os.getenv('GOOGLE_CLIENT_ID', '')
GOOGLE_CLIENT_SECRET = os.getenv('GOOGLE_CLIENT_SECRET', '')
# Where the OAuth callback sends the browser back to once linking is done --
# same-origin in prod (Nginx serves API + frontend together), but the dev
# backend (:8000) and frontend (:3000) are different origins.
FRONTEND_URL = os.getenv('FRONTEND_URL', 'http://localhost:3000')

# Shopping list auto-categorization (Claude API fallback for ingredients the
# built-in dictionary doesn't recognize) -- see
# household/services/ingredient_categorization.py. Left blank, the LLM
# fallback is just skipped and unrecognized items stay uncategorized until
# corrected by hand.
ANTHROPIC_API_KEY = os.getenv('ANTHROPIC_API_KEY', '')

# Social media recipe import (video transcription) -- see
# household/services/social_recipe_import.py. Left blank, that import mode
# reports itself as unconfigured instead of attempting a transcription.
# Also needs the `ffmpeg` binary installed on the server (checked separately,
# not an env var -- see DEPLOYMENT.md).
OPENAI_API_KEY = os.getenv('OPENAI_API_KEY', '')

# The test suite must never reach the real (billed) APIs, even when a dev
# .env holds real keys: recipe tests create ingredients, and each new one
# would otherwise trigger real categorization/unit-prediction calls. Tests
# that exercise an API path set a dummy key via override_settings and mock
# the HTTP call.
if len(sys.argv) > 1 and sys.argv[1] == 'test':
    ANTHROPIC_API_KEY = ''
    OPENAI_API_KEY = ''

# Nightly backups (DB snapshot + media, one .tar.gz per run) -- see
# household/management/commands/backup_db.py and DEPLOYMENT.md. BACKUP_DIR
# is the mounted NAS share; left blank, the command refuses to run.
BACKUP_DIR = os.getenv('BACKUP_DIR', '')
BACKUP_KEEP = int(os.getenv('BACKUP_KEEP', '7'))
# Comma-separated; falls back to every superuser's email when blank.
BACKUP_ALERT_EMAILS = [e.strip() for e in os.getenv('BACKUP_ALERT_EMAILS', '').split(',') if e.strip()]

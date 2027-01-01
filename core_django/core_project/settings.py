import os
from pathlib import Path
import dj_database_url

BASE_DIR = Path(__file__).resolve().parent.parent


def _require_env(name: str) -> str:
    value = os.environ.get(name, '').strip()
    if not value:
        raise ValueError(f"Missing required environment variable: {name}")
    return value


def _get_list_env(name: str) -> list[str]:
    raw = os.environ.get(name, '')
    return [item.strip() for item in raw.split(',') if item.strip()]


SECRET_KEY = _require_env('SECRET_KEY')
JWT_SECRET_KEY = _require_env('JWT_SECRET_KEY')

DEBUG = os.environ.get('DJANGO_DEBUG', '').lower() in ('true', '1', 't')

ALLOWED_HOSTS = _get_list_env('ALLOWED_HOSTS')
if not ALLOWED_HOSTS:
    raise ValueError("Missing required environment variable: ALLOWED_HOSTS")

INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'rest_framework',
    'corsheaders',
    'apps.assessments',
    'apps.exams',
    'apps.notes',
    'apps.flashcard_exercises',
    'apps.dictionary_zh',
    'apps.users',
    'apps.subscriptions',
    'apps.gamification',
    'apps.notifications',
    'apps.media',
    'apps.reports',
    'apps.xiaoyue_chat',
    'apps.community',
    'apps.leaderboard',
    'rest_framework_simplejwt',
    'rest_framework_simplejwt.token_blacklist',
]

AUTH_USER_MODEL = 'users.CustomUser'

MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'corsheaders.middleware.CorsMiddleware',
    'apps.community.middleware.CommunityFeatureFlagMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'apps.subscriptions.middleware.VolumeLimitMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]

ROOT_URLCONF = 'core_project.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [],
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

WSGI_APPLICATION = 'core_project.wsgi.application'

# PostgreSQL via DATABASE_URL
DATABASES = {
    'default': dj_database_url.config(
        default=_require_env('DATABASE_URL'),
        conn_max_age=60,
    )
}

LANGUAGE_CODE = 'en-us'
TIME_ZONE = 'Asia/Ho_Chi_Minh'
USE_I18N = True
USE_TZ = True

STATIC_URL = 'static/'
STATIC_ROOT = BASE_DIR / 'staticfiles'

MEDIA_URL = '/media/'
MEDIA_ROOT = BASE_DIR / 'media'

DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'

CORS_ALLOW_CREDENTIALS = True
CORS_ALLOWED_ORIGINS = _get_list_env('CORS_ALLOWED_ORIGINS')
CORS_ALLOWED_ORIGIN_REGEXES = _get_list_env('CORS_ALLOWED_ORIGIN_REGEXES')

CORS_EXPOSE_HEADERS = ['Retry-After']

from corsheaders.defaults import default_headers
CORS_ALLOW_HEADERS = list(default_headers) + [
    'x-guest-id',
]

CSRF_TRUSTED_ORIGINS = _get_list_env('CSRF_TRUSTED_ORIGINS')

# Cloudflare terminates SSL and forwards X-Forwarded-Proto
if not DEBUG:
    SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    
    SECURE_HSTS_SECONDS = 31536000
    SECURE_HSTS_INCLUDE_SUBDOMAINS = True
    SECURE_HSTS_PRELOAD = True
    SECURE_CONTENT_TYPE_NOSNIFF = True
    X_FRAME_OPTIONS = 'DENY'

CELERY_BROKER_URL = _require_env('CELERY_BROKER_URL')
CELERY_RESULT_BACKEND = _require_env('CELERY_RESULT_BACKEND')
CELERY_ACCEPT_CONTENT = ['json']
CELERY_TASK_SERIALIZER = 'json'
CELERY_RESULT_SERIALIZER = 'json'
CELERY_TIMEZONE = 'Asia/Ho_Chi_Minh'
CELERY_TASK_DEFAULT_QUEUE = 'queue_default'

from celery.schedules import crontab
CELERY_BEAT_SCHEDULE = {
    'calculate-streaks-every-midnight': {
        'task': 'apps.gamification.tasks.calculate_daily_streaks',
        'schedule': crontab(hour=0, minute=0),
    },
    'purge-old-pdf-exports-hourly': {
        'task': 'apps.notes.tasks.purge_old_pdf_exports_task',
        'schedule': crontab(minute=0),
    },
    'process-expired-subscriptions-nightly': {
        'task': 'apps.subscriptions.tasks.process_expired_subscriptions',
        'schedule': crontab(hour=0, minute=30),
    },
    'expire-pending-payment-orders': {
        'task': 'apps.subscriptions.tasks.expire_pending_payment_orders',
        'schedule': crontab(minute='*/5'),
    },
    'refresh-leaderboards-every-4h': {
        'task': 'apps.leaderboard.tasks.refresh_all_leaderboards',
        'schedule': crontab(minute=0, hour='*/4'),
    },
    'cleanup-old-leaderboard-snapshots': {
        'task': 'apps.leaderboard.tasks.cleanup_old_snapshots',
        'schedule': crontab(hour=1, minute=30),
    },
}

CACHES = {
    'default': {
        'BACKEND': 'django.core.cache.backends.redis.RedisCache',
        'LOCATION': _require_env('REDIS_CACHE_URL'),
    }
}

REST_FRAMEWORK = {
    'DEFAULT_THROTTLE_CLASSES': [
        'rest_framework.throttling.AnonRateThrottle',
        'rest_framework.throttling.UserRateThrottle',
    ],
    'DEFAULT_THROTTLE_RATES': {
        'anon': '30/minute',
        'user': '60/minute',
        'exam_fetch': '10/minute',
    },
    'NUM_PROXIES': 1,
    'DEFAULT_AUTHENTICATION_CLASSES': (
        'core_project.authentication.CookieJWTAuthentication',
    ),
    'EXCEPTION_HANDLER': 'core_project.exceptions.custom_exception_handler',
}

from datetime import timedelta
SIMPLE_JWT = {
    'ACCESS_TOKEN_LIFETIME': timedelta(minutes=60),
    'REFRESH_TOKEN_LIFETIME': timedelta(days=1),
    'ROTATE_REFRESH_TOKENS': True,
    'BLACKLIST_AFTER_ROTATION': True,
    'AUTH_HEADER_TYPES': ('Bearer',),
    'SIGNING_KEY': JWT_SECRET_KEY,
    
    'AUTH_COOKIE': 'access_token',
    'AUTH_COOKIE_REFRESH': 'refresh_token',
    'AUTH_COOKIE_SECURE': not DEBUG,
    'AUTH_COOKIE_HTTPONLY': True,
    'AUTH_COOKIE_SAME_SITE': 'Lax',
    'AUTH_COOKIE_USE_CSRF': True,
}

XIAOYUE_DATA_ROOT = os.environ.get('XIAOYUE_DATA_ROOT', '')
AI_SERVICE_AVAILABLE = os.environ.get('AI_SERVICE_AVAILABLE', '').lower() == 'true'
AI_SERVICE_ZH_URL = os.environ.get('AI_SERVICE_ZH_URL', '')

GOOGLE_CLOUD_PROJECT = os.environ.get('GOOGLE_CLOUD_PROJECT', '')
GOOGLE_CLOUD_LOCATION = os.environ.get('GOOGLE_CLOUD_LOCATION', '')
GOOGLE_CLOUD_TRANSLATE_LOCATION = os.environ.get('GOOGLE_CLOUD_TRANSLATE_LOCATION', '')
IMAGEN_LOCATION = os.environ.get('IMAGEN_LOCATION', '')
IMAGEN_MODEL_NAME = os.environ.get('IMAGEN_MODEL_NAME', '')
GS_BUCKET_NAME = os.environ.get('GS_BUCKET_NAME', '')
FIREBASE_CREDENTIALS_PATH = os.environ.get('FIREBASE_CREDENTIALS_PATH', '')

SEPAY_WEBHOOK_SECRET = os.environ.get('SEPAY_WEBHOOK_SECRET', '')
SEPAY_BANK_CODE = os.environ.get('SEPAY_BANK_CODE', '')
SEPAY_ACCOUNT_NUMBER = os.environ.get('SEPAY_ACCOUNT_NUMBER', '')
SEPAY_ACCOUNT_NAME = os.environ.get('SEPAY_ACCOUNT_NAME', '')
SEPAY_ORDER_PREFIX = os.environ.get('SEPAY_ORDER_PREFIX', '')
SEPAY_PAYMENT_TIMEOUT_MINUTES = int(_require_env('SEPAY_PAYMENT_TIMEOUT_MINUTES'))
VIETQR_BASE_URL = os.environ.get('VIETQR_BASE_URL', '')

BILLING_MODE = (
    'enable'
    if os.environ.get('BILLING_MODE', 'disabled').strip().lower() in ('enable', 'enabled')
    else 'disabled'
)
BILLING_ENABLED = BILLING_MODE == 'enable'

COMMUNITY_MODE = (
    'enable'
    if os.environ.get('COMMUNITY_MODE', 'disabled').strip().lower() in ('enable', 'enabled')
    else 'disabled'
)
COMMUNITY_ENABLED = COMMUNITY_MODE == 'enable'

TTS_DEFAULT_ZH_VOICE = os.environ.get('DEFAULT_ZH_VOICE', '')
TTS_VOICE_ZH_FEMALE = os.environ.get('TTS_VOICE_ZH_FEMALE', '')
TTS_VOICE_ZH_MALE = os.environ.get('TTS_VOICE_ZH_MALE', '')

PDF_CJK_FONT_URL = os.environ.get('PDF_CJK_FONT_URL', '')
HANZI_WRITER_CDN_URL = os.environ.get('HANZI_WRITER_CDN_URL', '')

GEMINI_MODEL_NAME = os.environ.get('GEMINI_MODEL_NAME', '')
GEMINI_EMBEDDING_MODEL = os.environ.get('GEMINI_EMBEDDING_MODEL', '')
EMBEDDING_DIMENSIONS = 768
CHAT_SUMMARY_CYCLE = int(_require_env('CHAT_SUMMARY_CYCLE'))
CHAT_RAG_THRESHOLD = int(_require_env('CHAT_RAG_THRESHOLD'))
CHAT_RAG_TOP_K = int(_require_env('CHAT_RAG_TOP_K'))

DJANGO_LOG_LEVEL = os.environ.get('DJANGO_LOG_LEVEL', 'INFO').upper()
LOGGING = {
    'version': 1,
    'disable_existing_loggers': False,
    'formatters': {
        'standard': {
            'format': '%(asctime)s [%(levelname)s] %(name)s: %(message)s',
        },
    },
    'handlers': {
        'console': {
            'class': 'logging.StreamHandler',
            'formatter': 'standard',
        },
    },
    'root': {
        'handlers': ['console'],
        'level': DJANGO_LOG_LEVEL,
    },
    'loggers': {
        'django': {
            'handlers': ['console'],
            'level': os.environ.get('DJANGO_FRAMEWORK_LOG_LEVEL', 'WARNING').upper(),
            'propagate': False,
        },
        'apps': {
            'handlers': ['console'],
            'level': DJANGO_LOG_LEVEL,
            'propagate': False,
        },
        'core_project': {
            'handlers': ['console'],
            'level': DJANGO_LOG_LEVEL,
            'propagate': False,
        },
    },
}
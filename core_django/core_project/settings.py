import os
from pathlib import Path
import dj_database_url

BASE_DIR = Path(__file__).resolve().parent.parent

SECRET_KEY = os.environ.get('SECRET_KEY', 'replace-this-in-production')
JWT_SECRET_KEY = os.environ.get('JWT_SECRET_KEY', 'replace-this-in-production')

DEBUG = os.environ.get('DJANGO_DEBUG', 'False').lower() in ('true', '1', 't')

if not DEBUG:
    if SECRET_KEY == 'replace-this-in-production':
        raise ValueError("SECRET_KEY must be set in production environment!")
    if JWT_SECRET_KEY == 'replace-this-in-production':
        raise ValueError("JWT_SECRET_KEY must be set in production environment!")

allowed_hosts_env = os.environ.get('ALLOWED_HOSTS', '')
ALLOWED_HOSTS = [host.strip() for host in allowed_hosts_env.split(',') if host.strip()]

if not ALLOWED_HOSTS:
    if DEBUG:
        ALLOWED_HOSTS = ['localhost', '127.0.0.1', '0.0.0.0']
    else:
        raise ValueError("ALLOWED_HOSTS must be set in production environment!")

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
]

AUTH_USER_MODEL = 'users.CustomUser'

MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'corsheaders.middleware.CorsMiddleware',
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

# PostgreSQL in Docker via DATABASE_URL; falls back to SQLite locally
DATABASES = {
    'default': dj_database_url.config(
        default=f'sqlite:///{BASE_DIR / "db.sqlite3"}',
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

# Cookie-based credentials require explicit CORS/CSRF configuration
CORS_ALLOW_CREDENTIALS = True
_cors_origins = os.environ.get('CORS_ALLOWED_ORIGINS', '')
CORS_ALLOWED_ORIGINS = [
    'http://localhost:3000',
    'http://127.0.0.1:3000',
]
if _cors_origins:
    CORS_ALLOWED_ORIGINS.extend([o.strip() for o in _cors_origins.split(',') if o.strip()])

_cors_regexes = os.environ.get('CORS_ALLOWED_ORIGIN_REGEXES', '')
CORS_ALLOWED_ORIGIN_REGEXES = [r.strip() for r in _cors_regexes.split(',') if r.strip()]

CORS_EXPOSE_HEADERS = ['Retry-After']

from corsheaders.defaults import default_headers
CORS_ALLOW_HEADERS = list(default_headers) + [
    'x-guest-id',
]

_csrf_origins = os.environ.get('CSRF_TRUSTED_ORIGINS', '')
CSRF_TRUSTED_ORIGINS = [o.strip() for o in _csrf_origins.split(',') if o.strip()]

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

CELERY_BROKER_URL = os.environ.get('CELERY_BROKER_URL', 'redis://redis:6379/0')
CELERY_RESULT_BACKEND = os.environ.get('CELERY_RESULT_BACKEND', 'redis://redis:6379/0')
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
        'LOCATION': os.environ.get('REDIS_CACHE_URL', 'redis://redis:6379/1'),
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

XIAOYUE_DATA_ROOT = os.environ.get('XIAOYUE_DATA_ROOT', '/data')
AI_SERVICE_AVAILABLE = os.environ.get('AI_SERVICE_AVAILABLE', 'True').lower() == 'true'

GOOGLE_CLOUD_PROJECT = os.environ.get('GOOGLE_CLOUD_PROJECT', '')
GOOGLE_CLOUD_LOCATION = os.environ.get('GOOGLE_CLOUD_LOCATION', 'asia-southeast1')
GOOGLE_CLOUD_TRANSLATE_LOCATION = os.environ.get('GOOGLE_CLOUD_TRANSLATE_LOCATION', 'global')
GS_BUCKET_NAME = os.environ.get('GS_BUCKET_NAME', '')
FIREBASE_CREDENTIALS_PATH = os.environ.get(
    'FIREBASE_CREDENTIALS_PATH',
    str(BASE_DIR / 'cnen-auth-key.json'),
)

SEPAY_WEBHOOK_SECRET = os.environ.get('SEPAY_WEBHOOK_SECRET', '')
SEPAY_BANK_CODE = os.environ.get('SEPAY_BANK_CODE', '')
SEPAY_ACCOUNT_NUMBER = os.environ.get('SEPAY_ACCOUNT_NUMBER', '')
SEPAY_ACCOUNT_NAME = os.environ.get('SEPAY_ACCOUNT_NAME', '')
SEPAY_ORDER_PREFIX = os.environ.get('SEPAY_ORDER_PREFIX', 'CNEN')
SEPAY_PAYMENT_TIMEOUT_MINUTES = int(os.environ.get('SEPAY_PAYMENT_TIMEOUT_MINUTES', '15'))
VIETQR_BASE_URL = os.environ.get('VIETQR_BASE_URL', 'https://img.vietqr.io/image/')

TTS_DEFAULT_ZH_VOICE = os.environ.get('DEFAULT_ZH_VOICE', 'zh-CN-XiaoxiaoNeural')
TTS_VOICE_ZH_FEMALE = os.environ.get('TTS_VOICE_ZH_FEMALE', 'zh-CN-XiaoxiaoNeural')
TTS_VOICE_ZH_MALE = os.environ.get('TTS_VOICE_ZH_MALE', 'zh-CN-YunxiNeural')

PDF_CJK_FONT_URL = os.environ.get(
    'PDF_CJK_FONT_URL',
    'https://github.com/google/fonts/raw/main/ofl/zcoolxiaowei/ZCOOLXiaoWei-Regular.ttf',
)
HANZI_WRITER_CDN_URL = os.environ.get(
    'HANZI_WRITER_CDN_URL',
    'https://cdn.jsdelivr.net/npm/hanzi-writer-data@2.0',
)

# Chat AI & RAG Configuration
GEMINI_MODEL_NAME = os.environ.get('GEMINI_MODEL_NAME', 'gemini-2.5-flash')
GEMINI_EMBEDDING_MODEL = os.environ.get('GEMINI_EMBEDDING_MODEL', 'text-embedding-004')
EMBEDDING_DIMENSIONS = 768
CHAT_SUMMARY_CYCLE = int(os.environ.get('CHAT_SUMMARY_CYCLE', '6'))
CHAT_RAG_THRESHOLD = int(os.environ.get('CHAT_RAG_THRESHOLD', '10'))
CHAT_RAG_TOP_K = int(os.environ.get('CHAT_RAG_TOP_K', '3'))
AZURE_SPEECH_CONFIDENCE_THRESHOLD = float(os.environ.get('AZURE_SPEECH_CONFIDENCE_THRESHOLD','0.6'))
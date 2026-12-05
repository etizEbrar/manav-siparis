"""
Manav sipariş uygulaması ayarları.

Ortam değişkenleri:
  DJANGO_SECRET_KEY      Üretimde zorunlu.
  DJANGO_DEBUG           "1" ise geliştirme modu. Varsayılan: DATABASE_URL yoksa 1, varsa 0.
  DJANGO_ALLOWED_HOSTS   Virgülle ayrılmış alan adları.
  DATABASE_URL           postgres://kullanici:sifre@sunucu:5432/veritabani
                         Verilmezse yerel SQLite (db.sqlite3) kullanılır.
  DJANGO_CSRF_TRUSTED_ORIGINS  Virgülle ayrılmış https://... adresleri.
"""

import os
from pathlib import Path
from urllib.parse import unquote, urlparse

BASE_DIR = Path(__file__).resolve().parent.parent

# Yerelde (DATABASE_URL yokken, SQLite) geliştirme modu açık; sunucuda (DATABASE_URL verilmişse)
# varsayılan olarak KAPALI. Böylece üretimde DJANGO_DEBUG'ı unutmak hata ayrıntılarını açığa çıkarmaz.
DEBUG = os.environ.get("DJANGO_DEBUG", "0" if os.environ.get("DATABASE_URL") else "1") == "1"

SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY")
if not SECRET_KEY:
    if not DEBUG:
        raise RuntimeError("Üretimde DJANGO_SECRET_KEY ortam değişkeni zorunludur.")
    SECRET_KEY = "yalnizca-yerel-gelistirme-icin-guvensiz-anahtar"

ALLOWED_HOSTS = [h.strip() for h in os.environ.get("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1,[::1]").split(",") if h.strip()]
if DEBUG:
    # Yerel ağdaki telefondan deneme yapılabilsin.
    ALLOWED_HOSTS.append("*")
CSRF_TRUSTED_ORIGINS = [o.strip() for o in os.environ.get("DJANGO_CSRF_TRUSTED_ORIGINS", "").split(",") if o.strip()]
# Render.com sitenin adresini kendisi verir (ör. manav-siparis.onrender.com).
RENDER_EXTERNAL_HOSTNAME = os.environ.get("RENDER_EXTERNAL_HOSTNAME")
if RENDER_EXTERNAL_HOSTNAME:
    ALLOWED_HOSTS.append(RENDER_EXTERNAL_HOSTNAME)
    CSRF_TRUSTED_ORIGINS.append(f"https://{RENDER_EXTERNAL_HOSTNAME}")

# Giriş sayfasında "şifremi unuttum" için gösterilecek manav telefonu (ör. 0532 123 45 67).
MANAV_TELEFON = os.environ.get("MANAV_TELEFON", "").strip()
MANAV_ADI = os.environ.get("MANAV_ADI", "").strip()  # ör. "Evren"

# Ziyaretçinin gerçek adresini taşıyan başlık (giriş kilidi ve kayıt sınırı için).
# Render'da uygulama her isteği Render'ın iç aracısından (127.0.0.1) görür; gerçek adresi Cloudflare
# CF-Connecting-IP başlığında verir ve bu başlığı sahte göndermeye çalışan isteği reddeder (403;
# canlıda denendi). X-Forwarded-For'un başına ise ziyaretçi istediğini yazabildiği için kullanılmaz.
# Başka bir sunucuda DJANGO_CLIENT_IP_HEADER ile değiştirilebilir; boşsa REMOTE_ADDR kullanılır.
CLIENT_IP_HEADER = os.environ.get(
    "DJANGO_CLIENT_IP_HEADER", "HTTP_CF_CONNECTING_IP" if RENDER_EXTERNAL_HOSTNAME else ""
)

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.humanize",
    "siparis",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.locale.LocaleMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "manav.urls"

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
                "siparis.context_processors.rol",
            ],
        },
    },
]

WSGI_APPLICATION = "manav.wsgi.application"


def _database_from_url(url: str) -> dict:
    parsed = urlparse(url)
    if parsed.scheme in ("postgres", "postgresql"):
        return {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": unquote(parsed.path.lstrip("/")),
            "USER": unquote(parsed.username or ""),
            "PASSWORD": unquote(parsed.password or ""),
            "HOST": parsed.hostname or "",
            "PORT": str(parsed.port or ""),
            "CONN_MAX_AGE": 60,
        }
    if parsed.scheme == "sqlite":
        return {"ENGINE": "django.db.backends.sqlite3", "NAME": parsed.path or BASE_DIR / "db.sqlite3"}
    raise RuntimeError(f"Desteklenmeyen DATABASE_URL şeması: {parsed.scheme}")


DATABASE_URL = os.environ.get("DATABASE_URL")
DATABASES = {
    "default": _database_from_url(DATABASE_URL)
    if DATABASE_URL
    else {"ENGINE": "django.db.backends.sqlite3", "NAME": BASE_DIR / "db.sqlite3", "OPTIONS": {"timeout": 20}}
}

# Giriş kilidi ve kayıt sınırı sayaçları önbellekte tutulur. Sunucuda gunicorn birden çok işçiyle
# çalışır; her işçinin ayrı bellek önbelleği olsaydı sınırlar işçi sayısıyla katlanır, her yeniden
# başlatmada sıfırlanırdı. Bu yüzden sunucuda (DATABASE_URL varken) ortak bir veritabanı tablosu
# kullanılır. Tabloyu "python manage.py createcachetable" kurar (render.yaml her açılışta çalıştırır).
if DATABASE_URL:
    CACHES = {
        "default": {
            "BACKEND": "django.core.cache.backends.db.DatabaseCache",
            "LOCATION": "manav_onbellek",
            # Varsayılan 300 kayıt dolunca sayaçlar silinmeye başlar; çok sayıda farklı adla deneme
            # yapan biri kendi kilidini böyle sildiremesin.
            "OPTIONS": {"MAX_ENTRIES": 20000},
        }
    }

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator", "OPTIONS": {"min_length": 8}},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "tr"
LANGUAGES = [("tr", "Türkçe")]
TIME_ZONE = "Europe/Istanbul"
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {
        "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"
        if DEBUG
        else "whitenoise.storage.CompressedManifestStaticFilesStorage"
    },
}

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

LOGIN_URL = "giris"
LOGIN_REDIRECT_URL = "yonlendir"
LOGOUT_REDIRECT_URL = "giris"

SESSION_COOKIE_AGE = 60 * 60 * 24 * 30  # Şube telefonlarında 30 gün oturum açık kalsın.
# Kendine özel çerez adları: aynı bilgisayarda (localhost) çalışan başka bir uygulamanın
# "csrftoken"/"sessionid" çerezleriyle karışıp "CSRF doğrulaması başarısız" hatası vermesin.
SESSION_COOKIE_NAME = "manav_oturum"
CSRF_COOKIE_NAME = "manav_csrf"
# CSRF hatasında İngilizce teknik sayfa yerine Türkçe, sade bir sayfa.
CSRF_FAILURE_VIEW = "siparis.errors.csrf_failure"
# Ekran mesajları (ör. yeni müşterinin kullanıcı adı ve şifresi) tarayıcı çerezinde değil,
# sunucudaki oturumda taşınır: Django'nun varsayılan mesaj çerezi imzalıdır ama şifreli değildir.
MESSAGE_STORAGE = "django.contrib.messages.storage.session.SessionStorage"

if not DEBUG:
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    SECURE_SSL_REDIRECT = os.environ.get("DJANGO_SSL_REDIRECT", "1") == "1"
    # HSTS: tarayıcı bu adresi bir yıl boyunca yalnızca HTTPS ile açar (oturum çerezleri zaten yalnızca
    # HTTPS'te çalışır, yani site HTTP ile hiç kullanılamaz). Alt alan adları ve "preload" bilinçli
    # olarak kapalı: ikisi de aynı alan adındaki başka siteleri etkiler, geri alınmaları aylar sürer.
    # Kapatmak için DJANGO_HSTS_SECONDS=0.
    SECURE_HSTS_SECONDS = int(os.environ.get("DJANGO_HSTS_SECONDS", str(365 * 24 * 60 * 60)))
    SECURE_CONTENT_TYPE_NOSNIFF = True

SILENCED_SYSTEM_CHECKS = [
    "security.W005",  # HSTS alt alan adları: bilinçli olarak kapalı (yukarıya bakın)
    "security.W021",  # HSTS preload: bilinçli olarak kapalı
]

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"console": {"class": "logging.StreamHandler"}},
    "root": {"handlers": ["console"], "level": "INFO" if not DEBUG else "WARNING"},
}

"""The Django settings for the adapter's tests; `conftest.py` loads them."""

SECRET_KEY = "test-only-not-secret"
ROOT_URLCONF = "tests.django.urls"
ALLOWED_HOSTS = ["testserver"]
INSTALLED_APPS = ["quilletcms.django"]
TEMPLATES = [
    {"BACKEND": "django.template.backends.django.DjangoTemplates", "APP_DIRS": True},
]
USE_TZ = True
QUILLET = {
    "api_url": "https://cms.test",
    "project": "acme",
    "env": "prod",
    "key_id": "app_test",
    "key_secret": "s3cret",
}

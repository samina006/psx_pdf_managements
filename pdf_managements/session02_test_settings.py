"""Isolated validation settings; never points to the existing application DB."""
from .settings import *
import tempfile

DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:",
                         "TEST": {"NAME": ":memory:"}}}

# Existing upload/view tests write files; keep their storage away from live media.
_test_media = tempfile.TemporaryDirectory(prefix="psx-session02-tests-")
MEDIA_ROOT = _test_media.name

# Never use an application's shared Redis cache during isolated validation.
CACHES = {'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache',
                      'LOCATION': 'isolated-market-tests'}}

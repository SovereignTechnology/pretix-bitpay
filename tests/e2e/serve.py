"""One shop on 127.0.0.1:$PORT, mails into files."""
import os

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "pretix.settings")
from django.conf import settings                    # NOQA: E402
from pretix.wsgi import application                 # NOQA: E402
from waitress import serve                          # NOQA: E402
from whitenoise import WhiteNoise                   # NOQA: E402

import pretix_bitpay                                # NOQA: E402  after pretix, which changes the path

with open(f"{os.environ['W']}/{os.environ['SHOP']}/plugin", "w") as f:
    f.write(f"{pretix_bitpay.__version__} {pretix_bitpay.__file__}")
settings.EMAIL_BACKEND = "django.core.mail.backends.filebased.EmailBackend"
settings.EMAIL_FILE_PATH = f"{os.environ['W']}/{os.environ['SHOP']}/mail"
serve(WhiteNoise(application, root=settings.STATIC_ROOT, prefix="/static/"), host="127.0.0.1", port=int(os.environ["PORT"]), threads=16)

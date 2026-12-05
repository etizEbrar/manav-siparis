from django.conf import settings
import hashlib
from pathlib import Path

_STATIC_DIR = Path(__file__).resolve().parent / "static" / "siparis"


def _static_version():
    h = hashlib.sha1()
    for f in sorted(_STATIC_DIR.glob("*")):
        h.update(f.name.encode())
        h.update(f.read_bytes())
    return h.hexdigest()[:10]


STATIC_V = _static_version()  # uygulama açılırken bir kez hesaplanır


def rol(request):
    user = getattr(request, "user", None)
    branch = None
    if user is not None and user.is_authenticated and not user.is_staff:
        branch = getattr(user, "branch", None)
    return {
        "static_v": STATIC_V,
        "manav_telefon": getattr(settings, "MANAV_TELEFON", ""),
        "manav_adi": getattr(settings, "MANAV_ADI", ""),
        "is_greengrocer": bool(user and user.is_authenticated and user.is_staff),
        "current_branch": branch,
    }

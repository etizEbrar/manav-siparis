"""Erişim denetimi: şube kimliği her zaman oturumdan türetilir."""

import ipaddress
from functools import wraps

from django.conf import settings

from django.contrib import messages
from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied

from .models import Branch

SESSION_GONE = "Oturumunuz kapanmış. Lütfen tekrar giriş yapın; yazdığınız miktarlar kaybolmadı."


def _branch_of(user):
    if not user.is_authenticated or user.is_staff:
        return None
    try:
        return user.branch
    except Branch.DoesNotExist:
        return None


def branch_required(view):
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        if not request.user.is_authenticated:
            if request.method == "POST":
                # Form doluyken oturum düştü: giriş ekranında nedenini söyle (taslak telefonda saklı).
                messages.info(request, SESSION_GONE)
            return redirect_to_login(request.get_full_path())
        branch = _branch_of(request.user)
        if branch is None:
            raise PermissionDenied("Bu sayfa yalnızca müşteri hesapları içindir.")
        request.branch = branch
        return view(request, *args, **kwargs)

    return wrapper


def staff_required(view):
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect_to_login(request.get_full_path())
        if not request.user.is_staff:
            raise PermissionDenied("Bu sayfa yalnızca manav yöneticisi içindir.")
        return view(request, *args, **kwargs)

    return wrapper


def client_ip(request) -> str:
    """Ziyaretçinin gerçek adresi: ayarlı güvenilir başlık (Render'da CF-Connecting-IP) geçerli bir
    adres içeriyorsa o, yoksa REMOTE_ADDR. Bozuk ya da uydurma değer anahtar olarak kullanılmaz."""
    header = getattr(settings, "CLIENT_IP_HEADER", "")
    value = (request.META.get(header) or "").strip() if header else ""
    if value:
        try:
            return str(ipaddress.ip_address(value))
        except ValueError:
            pass
    return request.META.get("REMOTE_ADDR", "")

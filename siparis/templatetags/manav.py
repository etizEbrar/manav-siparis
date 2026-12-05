from django import template
from django.utils import timezone

from siparis.units import format_quantity, tr_upper, unit_label

register = template.Library()


@register.filter
def miktar(value):
    return format_quantity(value)


@register.filter
def birim(code):
    return unit_label(code)


@register.filter
def buyuk(value):
    return tr_upper(str(value))


@register.filter
def gun_farki(d):
    """Teslim tarihini bugüne göre kısaca anlatır: Bugün / Yarın / 3 gün sonra / Geçti."""
    if not d:
        return ""
    today = timezone.localdate()
    diff = (d - today).days
    if diff == 0:
        return "Bugün"
    if diff == 1:
        return "Yarın"
    if diff > 1:
        return f"{diff} gün sonra"
    if diff == -1:
        return "Dün"
    return f"{-diff} gün önce"


@register.filter
def get(d, key):
    return d.get(key, "") if d else ""


@register.filter
def telefon(value):
    """05321234567 -> 0532 123 45 67 (diğer biçimler olduğu gibi kalır)."""
    s = str(value or "")
    if len(s) == 11 and s.isdigit() and s.startswith("0"):
        return f"{s[:4]} {s[4:7]} {s[7:9]} {s[9:]}"
    return s


MUSTERI_DURUM = {"yeni": "Alındı"}


@register.filter
def musteri_durum(order):
    """Restoranın gördüğü durum adı: manav için "Yeni" olan sipariş restorana "Alındı" görünür."""
    return MUSTERI_DURUM.get(order.status, order.get_status_display())


@register.filter
def cok_yuksek(quantity, unit):
    """Gram yerine kg yazılmış olabilecek miktar (ör. 500 kg muz): manav teyit etsin."""
    from siparis.services import BIG_KG
    try:
        return unit == "kg" and quantity >= BIG_KG
    except TypeError:
        return False

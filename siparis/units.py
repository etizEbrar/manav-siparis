"""Birimler, Türkçe ondalık ayrıştırma ve biçimlendirme (kesin Decimal aritmetiği)."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
import re

# kod: (görünen ad, boyut, temel birime çarpan, tam sayı zorunlu mu)
# Kütle birimleri kilograma çevrilerek toplanır. Sayı birimleri kendi aralarında bile
# birbirine çevrilmez: "adet", "bağ", "kasa" ayrı satırlarda kalır.
UNITS = {
    "kg": ("kg", "kutle", Decimal("1"), False),
    "g": ("g", "kutle", Decimal("0.001"), False),
    "adet": ("adet", "adet", Decimal("1"), True),
    "bag": ("bağ", "bag", Decimal("1"), True),
    "demet": ("demet", "demet", Decimal("1"), True),
    "kasa": ("kasa", "kasa", Decimal("1"), True),
    "paket": ("paket", "paket", Decimal("1"), True),
    "kutu": ("kutu", "kutu", Decimal("1"), True),
}

UNIT_CHOICES = [(code, data[0]) for code, data in UNITS.items()]
MAX_QUANTITY = Decimal("9999")


def unit_label(code: str) -> str:
    return UNITS.get(code, (code,))[0]


def unit_is_integer(code: str) -> bool:
    return UNITS.get(code, (None, None, None, True))[3]


def unit_dimension(code: str) -> str:
    return UNITS[code][1]


def to_base(quantity: Decimal, code: str) -> tuple[str, Decimal, str]:
    """Miktarı toplama için (boyut, miktar, gösterim birimi) olarak döndürür."""
    _, dim, factor, _ = UNITS[code]
    if dim == "kutle":
        return dim, quantity * factor, "kg"
    return dim, quantity, code


_NUM_RE = re.compile(r"^\d+(?:[.,]\d+)?$")


class QuantityError(ValueError):
    pass


def parse_quantity(raw: str, unit_code: str) -> Decimal | None:
    """Kullanıcı girişini ayrıştırır. Boş ise None döner, hatada QuantityError fırlatır.

    "1,5", "0,500", "2" ve telefon klavyelerinden gelen "1.5" kabul edilir.
    Binlik ayırıcı desteklenmez (sebze siparişinde gerekmez, belirsizlik yaratır).
    """
    s = (raw or "").strip().replace(" ", "")
    if s == "":
        return None
    if s.startswith("-"):
        raise QuantityError("Miktar negatif olamaz.")
    if s.startswith("+"):
        s = s[1:]
    if not _NUM_RE.match(s):
        raise QuantityError("Geçerli bir miktar girin (ör. 2 veya 1,5).")
    try:
        value = Decimal(s.replace(",", "."))
    except InvalidOperation:
        raise QuantityError("Geçerli bir miktar girin (ör. 2 veya 1,5).")
    if value < 0:
        raise QuantityError("Miktar negatif olamaz.")
    if unit_is_integer(unit_code) and value != value.to_integral_value():
        raise QuantityError(f"“{unit_label(unit_code)}” için tam sayı girin.")
    if value.as_tuple().exponent < -3 and value != value.quantize(Decimal("0.001")):
        raise QuantityError("En fazla 3 ondalık basamak girin.")
    if value > MAX_QUANTITY:
        raise QuantityError("Miktar çok büyük (en fazla 9999).")
    return value.quantize(Decimal("0.001"))


def format_quantity(value: Decimal | None) -> str:
    """Decimal değeri Türkçe biçimde yazar: 1.5 -> "1,5", 4.000 -> "4", 1250 -> "1.250"."""
    if value is None:
        return ""
    value = Decimal(value)
    normalized = value.normalize()
    if normalized == normalized.to_integral_value():
        whole, frac = str(int(normalized)), ""
    else:
        text = format(normalized, "f")
        whole, frac = text.split(".")
    neg = whole.startswith("-")
    whole = whole.lstrip("-")
    groups = []
    while len(whole) > 3:
        groups.insert(0, whole[-3:])
        whole = whole[:-3]
    groups.insert(0, whole)
    out = ".".join(groups)
    if frac:
        out += "," + frac
    return ("-" if neg else "") + out


def input_value(value: Decimal | None) -> str:
    """Form alanına yazılacak değer (binlik ayırıcısız, virgüllü)."""
    if value is None:
        return ""
    return format_quantity(value).replace(".", "")


def tr_lower(s: str) -> str:
    return s.replace("I", "ı").replace("İ", "i").lower()


def tr_upper(s: str) -> str:
    return s.replace("i", "İ").replace("ı", "I").upper()


def normalize_name(s: str) -> str:
    """Eşleştirme önerileri için ad normalleştirme."""
    s = tr_lower(s).translate(str.maketrans("çğıöşü", "cgiosu"))
    return re.sub(r"[^a-z0-9]", "", s)

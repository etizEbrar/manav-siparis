"""Müşteri (restoran) hesabı: kayıt formu ve yönetici formu aynı kuralları kullanır."""

import re
import unicodedata

from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from .catalog import give_standard_list
from .models import Branch
from .units import normalize_name

USERNAME_RE = re.compile(r"^[a-z0-9._-]{3,30}$")

# Django'nun Türkçesi "parola" der; ekranlarda her yerde "şifre" yazıyor. Kısa ve ne yapılacağını söyleyen hâlleri:
PASSWORD_ERRORS = {
    "password_too_short": "Şifre çok kısa; en az 8 karakter olmalı.",
    "password_too_common": "Bu şifre çok kolay tahmin edilir; başka bir şifre seçin.",
    "password_entirely_numeric": "Şifre yalnızca rakamlardan oluşamaz; harf de ekleyin.",
    "password_too_similar": "Şifre kullanıcı adına çok benziyor; başka bir şifre seçin.",
}


def clean_name(raw: str) -> str:
    """Restoran adı: kontrol ve görünmeyen biçim karakterleri (NUL, sıfır genişlikli boşluk, yazı
    yönünü çeviren işaretler…) atılır, boşluklar sadeleşir. Bunlar başka bir restoranla aynı
    görünen bir ad yazmaya, Excel dosyasını bozmaya ya da veritabanı hatasına yol açıyordu."""
    s = "".join(c for c in raw or "" if c.isspace() or unicodedata.category(c) not in ("Cc", "Cf"))
    return re.sub(r"\s+", " ", s).strip()[:120]


def name_key(name: str) -> str:
    """Benzer ad denetimi: büyük/küçük harf, Türkçe harf, şapka, boşluk ve noktalama farkı yok
    sayılır ("FİŞEKHANE", "fisekhane", "Fişek-hane" aynı ad sayılır). Fişte ad büyük harfle
    basıldığı için bunlar kâğıtta birbirinden ayırt edilemez."""
    return normalize_name(unicodedata.normalize("NFKD", name)) or unicodedata.normalize("NFKC", name).casefold()


def name_taken(name: str, *, exclude_pk=None) -> bool:
    key = name_key(name)
    return any(name_key(n) == key for n in Branch.objects.exclude(pk=exclude_pk).values_list("name", flat=True))


def normalize_username(raw: str) -> str:
    """"Karaköy" gibi yazılanı girişte kolay bir kullanıcı adına çevirir: karakoy."""
    s = (raw or "").strip().replace("I", "ı").replace("İ", "i").lower()
    s = s.translate(str.maketrans("çğıöşüâîû", "cgiosuaiu"))
    return re.sub(r"\s+", "", s)


def normalize_phone(raw: str) -> str:
    digits = re.sub(r"\D", "", raw or "")
    if digits.startswith("90") and len(digits) == 12:
        digits = "0" + digits[2:]
    if len(digits) == 10 and digits.startswith("5"):
        digits = "0" + digits
    return digits


def check_customer(name, phone, username_raw, password, *, phone_required=True):
    """Dönüş: (temizlenmiş veriler, {alan: hata})."""
    errors = {}
    name = clean_name(name)
    if not name:
        errors["name"] = "Restoranın adını yazın."
    elif name_taken(name):
        errors["name"] = "Bu adla kayıtlı bir restoran var."
    phone = normalize_phone(phone)
    if phone_required or phone:
        if not (10 <= len(phone) <= 13):
            errors["phone"] = "Geçerli bir telefon numarası yazın (ör. 0532 123 45 67)."
    username = normalize_username(username_raw)
    User = get_user_model()
    if not username:
        errors["username"] = "Bir kullanıcı adı seçin (ör. karakoy)."
    elif not USERNAME_RE.match(username):
        errors["username"] = "Kullanıcı adı 3–30 karakter olmalı; harf, rakam, nokta ya da tire kullanın."
    elif User.objects.filter(username__iexact=username).exists():
        errors["username"] = "Bu kullanıcı adı alınmış, başka bir tane seçin."
    if not password:
        errors["password"] = "Bir şifre belirleyin."
    else:
        try:
            validate_password(password, User(username=username))
        except ValidationError as e:
            errors["password"] = " ".join(PASSWORD_ERRORS.get(err.code, m) for err, m in zip(e.error_list, e.messages))
    return {"name": name, "phone": phone, "username": username, "password": password}, errors


@transaction.atomic
def create_customer(data, *, approved):
    """Onaylı müşteri hemen sipariş verebilir; onaysız (kendi kaydı) manavı bekler."""
    User = get_user_model()
    user = User(username=data["username"], is_active=approved)
    user.set_password(data["password"])
    user.save()
    branch = Branch.objects.create(
        name=data["name"], user=user, phone=data["phone"],
        awaiting_approval=not approved, catalog_confirmed_at=timezone.now(),
    )
    if approved:
        give_standard_list(branch)
    return branch

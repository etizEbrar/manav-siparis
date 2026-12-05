"""İş kuralları: sipariş doğrulama/kaydetme, tekrar taslağı, satın alma toplamı."""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
import re
import uuid

from django.db import IntegrityError, transaction
from django.utils import timezone

from .models import Branch, CatalogItem, Order, OrderLine, Product
from .units import QuantityError, format_quantity, input_value, parse_quantity, to_base, unit_label

MAX_DAYS_AHEAD = 60
_KEY_RE = re.compile(r"^[A-Za-z0-9-]{8,64}$")
_ID_RE = re.compile(r"[0-9]{1,18}")
# Excel'in ve PostgreSQL'in kabul etmediği kontrol karakterleri (sekme ve satır sonu kalır).
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def parse_id(raw) -> int | None:
    """Formdan ya da adresten gelen kimlik; yalnızca ASCII rakam. "²" str.isdigit() için rakamdır
    ama int() çeviremez, çok uzun bir sayı da int()'te hata verir: ikisi de 500 hatasıydı."""
    return int(raw) if isinstance(raw, str) and _ID_RE.fullmatch(raw) else None


def today_istanbul() -> date:
    return timezone.localdate()


def new_key() -> str:
    return uuid.uuid4().hex


@dataclass
class OrderFormResult:
    values: dict = field(default_factory=dict)      # item_id -> ham metin (form tekrar dolsun)
    errors: dict = field(default_factory=dict)      # item_id -> hata
    lines: list = field(default_factory=list)       # (item, Decimal)
    delivery_date: date | None = None
    delivery_raw: str = ""
    note: str = ""
    general_errors: list = field(default_factory=list)
    date_error: str = ""
    key: str = ""

    @property
    def ok(self):
        return not (self.errors or self.general_errors or self.date_error)


def parse_order_post(branch: Branch, data) -> OrderFormResult:
    """POST verisini yalnızca bu şubenin aktif katalog ürünlerine göre okur.

    Başka şubenin ürün kimlikleri ya da bir "şube" alanı gönderilse bile dikkate alınmaz.
    """
    res = OrderFormResult()
    items = list(branch.active_items())
    for item in items:
        raw = data.get(f"q_{item.pk}", "")
        res.values[item.pk] = raw
        try:
            qty = parse_quantity(raw, item.unit)
        except QuantityError as e:
            res.errors[item.pk] = str(e)
            continue
        if qty is not None and qty > 0:
            res.lines.append((item, qty))

    # Müşteri formu açıkken yönetici bir ürünü listeden kaldırdıysa, o ürüne yazılan miktar
    # sessizce kaybolmasın: müşteriye söyleyip listeyi kontrol etmesini isteyelim.
    active_ids = {item.pk for item in items}
    posted_ids = []
    for key, value in data.items():
        item_id = parse_id(key[2:]) if key.startswith("q_") else None
        if item_id is not None and (value or "").strip() not in ("", "0") and item_id not in active_ids:
            posted_ids.append(item_id)
    if posted_ids:
        gone = list(branch.items.filter(pk__in=posted_ids, is_active=False).values_list("display_name", flat=True))
        if gone:
            res.general_errors.append(
                "Siz sipariş verirken ürün listesi değişti. Artık listede olmayan: "
                + ", ".join(gone) + ". Lütfen listeyi kontrol edip tekrar gönderin."
            )

    res.delivery_raw = (data.get("delivery_date") or "").strip()
    if not res.delivery_raw:
        res.date_error = "Teslim tarihini seçin."
    else:
        try:
            d = date.fromisoformat(res.delivery_raw)
        except ValueError:
            res.date_error = "Geçerli bir teslim tarihi seçin."
        else:
            today = today_istanbul()
            if d < today:
                res.date_error = "Teslim tarihi geçmiş bir gün olamaz."
            elif d > today + timedelta(days=MAX_DAYS_AHEAD):
                res.date_error = f"Teslim tarihi en fazla {MAX_DAYS_AHEAD} gün sonrası olabilir."
            else:
                res.delivery_date = d

    res.note = _CONTROL_RE.sub("", data.get("note") or "").strip()[:1000]
    if not res.lines and not res.errors:
        res.general_errors.append("En az bir ürün için miktar girin.")

    key = (data.get("idempotency_key") or "").strip()
    res.key = key if _KEY_RE.match(key) else ""
    if not res.key:
        res.general_errors.append("Form süresi doldu, lütfen sayfayı yenileyip tekrar deneyin.")
    return res


BIG_KG = 50


def big_quantity_warnings(lines):
    """kg ile çok yüksek miktarlar (ör. gram yerine kg yazılmış "500") için uyarılar."""
    out = {}
    for item, qty in lines:
        if item.unit == "kg" and qty >= BIG_KG:
            # Önerilen değer de girilebilir olsun: gram tam sayıya yuvarlanır (en fazla 3 ondalık).
            as_kg = qty.to_integral_value(rounding=ROUND_HALF_UP) / 1000
            out[item.pk] = f"{format_quantity(qty)} kg doğru mu? Gram demek istediyseniz {format_quantity(as_kg)} yazın."
    return out


def _lines_signature(lines):
    return sorted((item.pk, qty) for item, qty in lines)


def create_order_idempotent(branch: Branch, user, res: OrderFormResult, repeated_from=None):
    """Aynı (şube, anahtar) için yalnızca bir sipariş oluşturur.

    Dönüş: (sipariş, yeni_mi, farkli_mi). Tekrar gönderimde ilk sipariş döner; içerik
    farklıysa farkli_mi=True olur ki kullanıcı uyarılabilsin.
    """
    existing = Order.objects.filter(branch=branch, idempotency_key=res.key).first()
    if existing:
        return existing, False, _differs(existing, res)
    try:
        with transaction.atomic():
            order = Order.objects.create(
                branch=branch,
                branch_name=branch.name,
                delivery_date=res.delivery_date,
                note=res.note,
                created_by=user,
                idempotency_key=res.key,
                repeated_from=repeated_from,
            )
            OrderLine.objects.bulk_create(
                [
                    OrderLine(
                        order=order,
                        position=i,
                        catalog_item=item,
                        product_id=item.product_id,
                        product_name=item.display_name,
                        unit=item.unit,
                        quantity=qty,
                    )
                    for i, (item, qty) in enumerate(res.lines, start=1)
                ]
            )
    except IntegrityError:
        # Eşzamanlı ikinci istek (çift dokunma) aynı anahtarla yarıştıysa ilk kaydı döndür.
        existing = Order.objects.get(branch=branch, idempotency_key=res.key)
        return existing, False, _differs(existing, res)
    return order, True, False


def _differs(order: Order, res: OrderFormResult) -> bool:
    saved = sorted((l.catalog_item_id, l.quantity) for l in order.lines.all())
    return saved != _lines_signature(res.lines) or order.delivery_date != res.delivery_date


@dataclass
class RepeatDraft:
    source: Order
    values: dict          # item_id -> ön doldurulmuş metin
    flags: dict           # item_id -> uyarı metni
    removed: list         # listeden çıkarılmış ürünler (ad, miktar metni)


def build_repeat_draft(branch: Branch) -> RepeatDraft | None:
    last = branch.orders.order_by("-created_at", "-id").prefetch_related("lines").first()
    if not last:
        return None
    active = {i.pk: i for i in branch.active_items()}
    values, flags, removed = {}, {}, []
    for line in last.lines.all():
        item = active.get(line.catalog_item_id)
        prev = f"{input_value(line.quantity)} {unit_label(line.unit)}"
        if item is None:
            removed.append((line.product_name, prev))
            continue
        if item.unit != line.unit:
            flags[item.pk] = f"Birim değişti: son siparişte {prev} idi. Miktarı yeni birime göre girin."
            continue
        values[item.pk] = input_value(line.quantity)
        if item.display_name != line.product_name:
            flags[item.pk] = f"Ürün adı değişti (önceki: {line.product_name}). Miktarı kontrol edin."
    return RepeatDraft(source=last, values=values, flags=flags, removed=removed)


# --- Satın alma listesi -----------------------------------------------------

@dataclass
class PurchaseRow:
    product: Product
    unit_code: str
    total: Decimal = Decimal("0")
    parts: list = field(default_factory=list)  # (şube adı, miktar, birim kodu)

    @property
    def unit(self):
        return unit_label(self.unit_code)


def purchasing_rows(delivery_date: date, statuses=None):
    lines = (
        OrderLine.objects.filter(order__delivery_date=delivery_date)
        .select_related("order", "product", "product__merged_into")
        .order_by("order__branch_name", "order_id", "position")
    )
    if statuses:
        lines = lines.filter(order__status__in=statuses)
    rows: "OrderedDict[tuple, PurchaseRow]" = OrderedDict()
    product_cache = {}
    for line in lines:
        if line.product_id not in product_cache:
            product_cache[line.product_id] = line.product.resolved()
        product = product_cache[line.product_id]
        dim, qty, unit_code = to_base(line.quantity, line.unit)
        key = (product.pk, dim, unit_code)
        row = rows.get(key)
        if row is None:
            row = rows[key] = PurchaseRow(product=product, unit_code=unit_code)
        row.total += qty
        for i, (b, q, u) in enumerate(row.parts):  # aynı müşteri + birim tek pay olarak yazılsın
            if b == line.order.branch_name and u == line.unit:
                row.parts[i] = (b, q + line.quantity, u)
                break
        else:
            row.parts.append((line.order.branch_name, line.quantity, line.unit))
    result = list(rows.values())
    result.sort(key=lambda r: (_sort_key(r.product.name), r.unit_code))
    return result


_TR_ORDER = "abcçdefgğhıijklmnoöprsştuüvyz"


def _sort_key(s: str):
    from .units import tr_lower

    return [(_TR_ORDER.index(c) if c in _TR_ORDER else 100 + ord(c)) for c in tr_lower(s)]


def tr_sort_key(s: str):
    return _sort_key(s)

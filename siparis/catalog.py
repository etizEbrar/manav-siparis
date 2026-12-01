"""Ürün listesi yönetimi.

İki katman var:
- Ortak ürün listesi (Product.in_standard_list): yöneticinin tek yerden yönettiği liste.
  Buradaki her değişiklik tüm müşterilerin listesine yansır.
- Müşteri listesi (CatalogItem): müşterinin sipariş ekranında gördüğü satırlar. Ortak listeden
  gelir; gerekirse bir müşteriye özel ürün eklenebilir ya da bir ürün gizlenebilir.
Siparişler ad/birim kopyası sakladığı için liste değişiklikleri eski siparişleri değiştirmez.
"""

from django.db import transaction
from django.db.models import Max

from .models import Branch, CatalogItem, Product
from .units import UNITS, UNIT_CHOICES, normalize_name


# --- Müşteriye özel satırlar ---------------------------------------------------

def add_item(branch: Branch, name: str, unit: str, *, unit_confirmed=True, review_note="", product=None, position=None):
    if position is None:
        position = (branch.items.aggregate(m=Max("position"))["m"] or 0) + 1
    if product is None:
        product = Product.objects.create(name=name.strip(), unit=unit)
    return CatalogItem.objects.create(
        branch=branch,
        display_name=name.strip(),
        unit=unit,
        unit_confirmed=unit_confirmed,
        position=position,
        product=product,
        review_note=review_note,
    )


@transaction.atomic
def map_item_to_product(item: CatalogItem, target: Product):
    """Bir müşteri satırını başka bir ortak ürüne bağlar (satın alma listesinde birlikte toplanır)."""
    target = target.resolved()
    old = item.product
    if old.pk == target.pk:
        return
    item.product = target
    item.save(update_fields=["product"])
    if not old.catalog_items.exists() and not old.in_standard_list:
        old.merged_into = target
        old.save(update_fields=["merged_into"])
        Product.objects.filter(merged_into=old).update(merged_into=target)


# --- Ortak ürün listesi ---------------------------------------------------------

def standard_products():
    return Product.objects.filter(in_standard_list=True, merged_into__isnull=True).order_by("position", "id")


def give_standard_list(branch: Branch):
    """Yeni müşteriye ortak listenin tamamını verir."""
    have = set(branch.items.values_list("product_id", flat=True))
    CatalogItem.objects.bulk_create(
        [
            CatalogItem(branch=branch, display_name=p.name, unit=p.unit, position=p.position, product=p)
            for p in standard_products()
            if p.pk not in have
        ]
    )


def _push(product: Product, *, activate=False):
    """Ortak ürünü tüm müşterilere yansıtır."""
    for branch in Branch.objects.all():
        item = branch.items.filter(product=product).first()
        if item is None:
            if product.in_standard_list:
                CatalogItem.objects.create(
                    branch=branch, display_name=product.name, unit=product.unit,
                    position=product.position, product=product,
                )
            continue
        item.display_name = product.name
        item.unit = product.unit
        item.position = product.position
        item.unit_confirmed = True
        if not product.in_standard_list:
            item.is_active = False
        elif activate:
            item.is_active = True
        item.save()


def parse_lines(text):
    """Her satır: "Ürün adı" ya da "Ürün adı ; birim". Dönüş: ([(ad, birim|None)], [hatalar])."""
    labels = {v.lower(): k for k, v in UNIT_CHOICES}
    labels.update({k: k for k in UNITS})
    labels.update({"bag": "bag", "kilo": "kg", "gr": "g", "gram": "g"})
    out, errors, seen = [], [], set()
    for n, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip().lstrip("-•*").strip()
        if not line:
            continue
        name, _, unit = line.partition(";")
        name, unit = name.strip()[:120], unit.strip().lower()
        if not name:
            errors.append(f"{n}. satırda ürün adı yok.")
            continue
        code = labels.get(unit) if unit else None
        if unit and not code:
            errors.append(f"{n}. satır: “{unit}” tanınmayan birim. Kullanılabilecekler: kg, g, adet, bağ, demet, kasa, paket, kutu.")
            continue
        key = normalize_name(name)
        if key in seen:
            continue
        seen.add(key)
        out.append((name, code))
    return out, errors


@transaction.atomic
def add_standard(entries, default_unit="kg"):
    """Ortak listenin sonuna ürün ekler (zaten varsa atlar). Eklenen sayısını döndürür."""
    existing = {normalize_name(p.name): p for p in standard_products()}
    pos = (Product.objects.filter(in_standard_list=True).aggregate(m=Max("position"))["m"] or 0)
    added = 0
    for name, unit in entries:
        if normalize_name(name) in existing:
            continue
        pos += 1
        p = Product.objects.create(name=name, unit=unit or default_unit, position=pos, in_standard_list=True)
        existing[normalize_name(name)] = p
        _push(p, activate=True)
        added += 1
    return added


@transaction.atomic
def update_standard(product: Product, *, name=None, unit=None, position=None):
    if name is not None:
        product.name = name
    if unit is not None:
        product.unit = unit
    if position is not None:
        product.position = position
    product.save()
    _push(product)


@transaction.atomic
def remove_standard(product: Product):
    product.in_standard_list = False
    product.save(update_fields=["in_standard_list"])
    _push(product)

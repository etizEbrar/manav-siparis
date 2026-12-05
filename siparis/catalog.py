"""Ürün listesi yönetimi.

İki katman var:
- Ortak ürün listesi (Product.in_standard_list): yöneticinin tek yerden yönettiği liste.
  Buradaki her değişiklik tüm müşterilerin listesine yansır.
- Müşteri listesi (CatalogItem): müşterinin sipariş ekranında gördüğü satırlar. Ortak listeden
  gelir; gerekirse bir müşteriye özel ürün eklenebilir ya da bir ürün gizlenebilir.
Siparişler ad/birim kopyası sakladığı için liste değişiklikleri eski siparişleri değiştirmez.
"""

from collections import defaultdict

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


def _push(products, *, activate=False):
    """Ortak ürün(ler)i tüm müşterilere yansıtır.

    Her müşteride ürünün (sıraya göre) ilk satırı ortak ürünün adını, birimini ve sırasını alır;
    ürün ortak listeden çıktıysa gizlenir. Satırı olmayan müşteriye, ürün ortak listedeyse eklenir.
    Müşteri başına değil ürün başına tek sorgu: 50 ürün x 35 müşteri binlerce sorgu sürmesin.
    """
    products = [products] if isinstance(products, Product) else list(products)
    if not products:
        return
    first, extra = {}, defaultdict(list)  # (ürün, müşteri) -> ilk satır; ürün -> diğer satırlar
    for pk, product_id, branch_id in (
        CatalogItem.objects.filter(product__in=products)
        .order_by("product_id", "branch_id", "position", "id")
        .values_list("pk", "product_id", "branch_id")
    ):
        if (product_id, branch_id) in first:
            extra[product_id].append(pk)  # aynı ürüne bağlanmış müşteriye özel satır: dokunulmaz
        else:
            first[(product_id, branch_id)] = pk
    has_items = {product_id for product_id, _ in first}
    branch_ids = list(Branch.objects.values_list("pk", flat=True)) if any(p.in_standard_list for p in products) else []
    new_items = []
    for p in products:
        if p.pk in has_items:
            changes = {"display_name": p.name, "unit": p.unit, "position": p.position, "unit_confirmed": True}
            if not p.in_standard_list:
                changes["is_active"] = False
            elif activate:
                changes["is_active"] = True
            CatalogItem.objects.filter(product=p).exclude(pk__in=extra[p.pk]).update(**changes)
        if p.in_standard_list:
            new_items += [
                CatalogItem(branch_id=b, display_name=p.name, unit=p.unit, position=p.position, product=p)
                for b in branch_ids
                if (p.pk, b) not in first
            ]
    CatalogItem.objects.bulk_create(new_items)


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
    # Daha önce listeden çıkarılmış aynı adlı ürün: yeni ürün açmak yerine o geri getirilir. Böylece
    # satın alma listesinde iki ayrı "Patates" olmaz, "son siparişi tekrarla" da ürünü tanır.
    removed = {
        normalize_name(p.name): p
        for p in Product.objects.filter(in_standard_list=False, merged_into__isnull=True).order_by("id")
    }
    pos = (Product.objects.filter(in_standard_list=True).aggregate(m=Max("position"))["m"] or 0)
    added = []
    for name, unit in entries:
        if normalize_name(name) in existing:
            continue
        pos += 1
        p = removed.get(normalize_name(name))
        if p is not None:
            p.name, p.position, p.in_standard_list = name, pos, True
            if unit:
                p.unit = unit
            p.save(update_fields=["name", "position", "in_standard_list", "unit"])
        else:
            p = Product.objects.create(name=name, unit=unit or default_unit, position=pos, in_standard_list=True)
        existing[normalize_name(name)] = p
        added.append(p)
    _push(added, activate=True)
    return len(added)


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
def update_standard_many(products):
    """Adı, birimi ya da sırası değiştirilmiş ortak ürünleri kaydeder ve tüm müşterilere yansıtır."""
    products = list(products)
    Product.objects.bulk_update(products, ["name", "unit", "position"])
    _push(products)


@transaction.atomic
def remove_standard(products):
    """Ürün(ler)i ortak listeden çıkarır; tüm müşterilerin listesinde gizlenir (eski siparişler kalır)."""
    products = [products] if isinstance(products, Product) else list(products)
    Product.objects.filter(pk__in=[p.pk for p in products]).update(in_standard_list=False)
    for p in products:
        p.in_standard_list = False
    _push(products)

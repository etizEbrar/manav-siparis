"""Manav yönetim ekranları."""

from datetime import date, timedelta
from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Count, Max, Q
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from . import excel
from .access import staff_required
from .musteri import check_customer, clean_name, create_customer, name_taken
from .catalog import (
    add_item, add_standard, give_standard_list, map_item_to_product, parse_lines,
    remove_standard, standard_products, update_standard,
)
from .models import Branch, CatalogItem, Order, Product
from .services import parse_id, purchasing_rows, today_istanbul, tr_sort_key
from .units import UNIT_CHOICES, UNITS

User = get_user_model()


def _parse_date(raw):
    try:
        return date.fromisoformat(raw) if raw else None
    except ValueError:
        return None


def _filters(request):
    f = {
        "sube": request.GET.get("sube", ""),
        "tarih": request.GET.get("tarih", ""),
        "durum": request.GET.get("durum", ""),
        "liste": "teslim" if request.GET.get("liste") == "teslim" else "bekleyen",
    }
    if not _parse_date(f["tarih"]):
        f["tarih"] = ""
    if parse_id(f["sube"]) is None:
        f["sube"] = ""
    if f["durum"] not in Order.Status.values:
        f["durum"] = ""
    return f


def _queue(f):
    """Bekleyenler: ilk gelen en üstte (FIFO). Teslim edilenler: en son teslim edilen üstte."""
    qs = Order.objects.annotate(line_count=Count("lines"))
    if f["sube"]:
        qs = qs.filter(branch_id=int(f["sube"]))
    if f["tarih"]:
        qs = qs.filter(delivery_date=_parse_date(f["tarih"]))
    if f["durum"]:
        qs = qs.filter(status=f["durum"])
    if f["liste"] == "teslim":
        return qs.filter(status=Order.Status.TESLIM).order_by("-status_changed_at", "-id")[:100]
    return qs.exclude(status=Order.Status.TESLIM).order_by("created_at", "id")[:300]


def _dashboard_ctx(request, selected=None):
    f = _filters(request)
    orders = list(_queue(f))
    selected_id = parse_id(request.GET.get("siparis", ""))
    if selected is None and selected_id is not None:
        selected = Order.objects.filter(pk=selected_id).first()
    if selected is None and orders and f["liste"] == "bekleyen" and "bos" not in request.GET:
        selected = orders[0]  # sayfa açılınca sıradaki ilk sipariş hazır gelsin
    if selected is not None:
        selected = Order.objects.prefetch_related("lines").get(pk=selected.pk)
    today = today_istanbul()
    base_qs = {k: v for k, v in f.items() if v and not (k == "liste" and v == "bekleyen")}
    return {
        "orders": orders,
        "selected": selected,
        "filters": f,
        "filter_qs": urlencode(base_qs),
        "filters_on": bool(f["sube"] or f["tarih"] or f["durum"]),
        "branches": Branch.objects.filter(awaiting_approval=False),
        "statuses": Order.Status.choices,
        "today": today,
        "tomorrow": today + timedelta(days=1),
        "new_count": Order.objects.filter(status=Order.Status.YENI).count(),
        "waiting_count": Order.objects.exclude(status=Order.Status.TESLIM).count(),
        "now": timezone.localtime(),
        "pending_signups": Branch.objects.filter(awaiting_approval=True).count(),
    }


@staff_required
def dashboard(request):
    return render(request, "siparis/admin_dashboard.html", _dashboard_ctx(request))


@staff_required
def dashboard_rows(request):
    """Yoklama (polling) uç noktası: yalnızca soldaki sıra listesini döndürür."""
    return render(request, "siparis/_admin_order_rows.html", _dashboard_ctx(request))


@staff_required
def order_slip(request, pk):
    """Bir siparişin fişi: siparişler ekranında o sipariş seçili olarak açılır."""
    order = get_object_or_404(Order, pk=pk)
    return render(request, "siparis/admin_dashboard.html", _dashboard_ctx(request, selected=order))


@staff_required
def order_slip_xlsx(request, pk):
    order = get_object_or_404(Order.objects.prefetch_related("lines"), pk=pk)
    return excel.picking_slip_xlsx(order)


@staff_required
@require_POST
def order_status(request, pk):
    order = get_object_or_404(Order, pk=pk)
    status = request.POST.get("status")
    if status not in Order.Status.values:
        messages.error(request, "Geçersiz durum.")
    elif status != order.status:
        order.status = status
        order.status_changed_at = timezone.now()
        order.save(update_fields=["status", "status_changed_at"])
        if status == Order.Status.TESLIM:
            messages.success(request, f"{order.branch_name} (No {order.number}) teslim edildi; listeden çıktı.")
    nxt = request.POST.get("next", "")
    if status == Order.Status.TESLIM:
        # Teslim edilen sıradan çıkar; sıradaki ilk sipariş açılsın.
        return redirect("yonetim_panel")
    if nxt and url_has_allowed_host_and_scheme(nxt, allowed_hosts={request.get_host()}):
        return redirect(nxt)
    return redirect("yonetim_siparis", pk=order.pk)


def _purchasing_date(request):
    d = _parse_date(request.GET.get("tarih", ""))
    return d or today_istanbul() + timedelta(days=1)


@staff_required
def purchasing(request):
    d = _purchasing_date(request)
    rows = purchasing_rows(d)
    orders = Order.objects.filter(delivery_date=d).order_by("branch_name", "id")
    today = today_istanbul()
    return render(
        request,
        "siparis/admin_purchasing.html",
        {"date": d, "rows": rows, "orders": orders, "today": today, "tomorrow": today + timedelta(days=1)},
    )


@staff_required
def daily_slips_xlsx(request):
    d = _purchasing_date(request)
    orders = list(Order.objects.filter(delivery_date=d).prefetch_related("lines").order_by("branch_name", "id"))
    return excel.daily_slips_xlsx(d, orders)


@staff_required
def purchasing_xlsx(request):
    d = _purchasing_date(request)
    return excel.purchasing_xlsx(d, purchasing_rows(d))


# --- Şubeler -----------------------------------------------------------------

def _password_errors(password, password2, user):
    errors = []
    if not password:
        errors.append("Şifre girin.")
    elif password != password2:
        errors.append("Şifreler eşleşmiyor.")
    else:
        try:
            validate_password(password, user)
        except ValidationError as e:
            errors.extend(e.messages)
    return errors


@staff_required
def branch_list(request):
    if request.method == "POST" and request.POST.get("action") in ("approve", "reject"):
        return _decide_signup(request)
    pending = Branch.objects.filter(awaiting_approval=True).select_related("user").order_by("created_at")
    branches = Branch.objects.filter(awaiting_approval=False).select_related("user").annotate(
        item_count=Count("items", filter=Q(items__is_active=True)),
        unconfirmed=Count("items", filter=Q(items__is_active=True, items__unit_confirmed=False)),
        order_count=Count("orders", distinct=True),
        last_order=Max("orders__created_at"),
    )
    form = {"name": "", "phone": "", "username": "", "password": ""}
    errors = {}
    if request.method == "POST":
        form = {k: (request.POST.get(k) or "").strip()[:150] for k in form}
        data, errors = check_customer(form["name"], form["phone"], form["username"], form["password"], phone_required=False)
        if not errors:
            try:
                branch = create_customer(data, approved=True)
            except IntegrityError:
                errors["genel"] = "Bu ad ya da kullanıcı adı az önce alındı."
            else:
                messages.success(
                    request,
                    f"“{branch.name}” eklendi. Kullanıcı adı: {branch.user.username} · Şifre: {data['password']} — "
                    "bu bilgileri restorana iletin. Hemen sipariş verebilir.",
                )
                return redirect("yonetim_subeler")
    return render(
        request, "siparis/admin_branches.html",
        {"branches": branches, "pending": pending, "form": form, "errors": errors},
    )


@transaction.atomic
def _decide_signup(request):
    branch = get_object_or_404(
        Branch.objects.select_for_update().select_related("user"),
        pk=parse_id(request.POST.get("branch")), awaiting_approval=True,
    )
    if request.POST["action"] == "approve":
        branch.awaiting_approval = False
        branch.catalog_confirmed_at = timezone.now()
        branch.save(update_fields=["awaiting_approval", "catalog_confirmed_at"])
        give_standard_list(branch)
        branch.user.is_active = True
        branch.user.save(update_fields=["is_active"])
        messages.success(request, f"“{branch.name}” onaylandı. Kullanıcı adı: {branch.user.username}. Artık sipariş verebilir.")
    else:
        name, user = branch.name, branch.user
        branch.delete()  # onaylanmamış kaydın siparişi olamaz
        user.delete()
        messages.success(request, f"“{name}” kaydı reddedildi ve silindi.")
    return redirect("yonetim_subeler")


@staff_required
def branch_detail(request, pk):
    branch = get_object_or_404(Branch.objects.select_related("user"), pk=pk)
    errors = []
    if request.method == "POST":
        action = request.POST.get("action")
        user = branch.user
        if action == "rename":
            name = clean_name(request.POST.get("name", ""))
            if not name:
                errors.append("Müşteri adını girin.")
            elif name_taken(name, exclude_pk=branch.pk):
                errors.append("Bu adla bir müşteri zaten var.")
            else:
                branch.name = name
                branch.save(update_fields=["name"])
                messages.success(request, "Ad güncellendi. Eski siparişler gönderildikleri adla kalır.")
                return redirect("yonetim_sube", pk=branch.pk)
        elif action == "password":
            p1 = request.POST.get("password", "")
            p2 = request.POST.get("password2", p1)  # tekrar alanı yok; manav şifreyi ekranda görüyor
            errors += _password_errors(p1, p2, user)
            if not errors:
                user.set_password(p1)
                opened = not user.is_active and branch.catalog_confirmed
                if opened:
                    user.is_active = True
                user.save(update_fields=["password", "is_active"])
                messages.success(
                    request,
                    "Şifre kaydedildi ve giriş açıldı." if opened
                    else "Yeni şifre kaydedildi. Müşteri yeni şifreyle giriş yapmalı.",
                )
                return redirect("yonetim_sube", pk=branch.pk)
        elif action == "activate":
            if not branch.catalog_confirmed:
                errors.append("Önce ürün listesini onaylayın.")
            elif not user.has_usable_password():
                errors.append("Önce bu müşteri için bir şifre belirleyin.")
            else:
                user.is_active = True
                user.save(update_fields=["is_active"])
                messages.success(request, f"“{branch.name}” girişi açıldı.")
                return redirect("yonetim_sube", pk=branch.pk)
        elif action == "deactivate":
            user.is_active = False
            user.save(update_fields=["is_active"])
            messages.success(request, f"“{branch.name}” girişi kapatıldı. Açık oturumlar artık çalışmaz.")
            return redirect("yonetim_sube", pk=branch.pk)
        elif action == "delete":
            name, n = branch.name, branch.orders.count()
            with transaction.atomic():
                branch.orders.all().delete()   # sipariş satırları da silinir
                branch.delete()                # müşteriye özel ürün satırları da silinir
                user.delete()
            messages.success(request, f"“{name}” silindi" + (f" ({n} siparişiyle birlikte)." if n else "."))
            return redirect("yonetim_subeler")
    return render(
        request,
        "siparis/admin_branch_detail.html",
        {
            "branch": branch,
            "errors": errors,
            "recent": branch.orders.all()[:10],
            "unconfirmed": branch.unconfirmed_count(),
            "has_password": branch.user.has_usable_password(),
            "order_count": branch.orders.count(),
        },
    )


# --- Katalog -----------------------------------------------------------------

def _product_choices():
    products = list(
        Product.objects.filter(merged_into__isnull=True)
        .prefetch_related("catalog_items__branch")
    )
    out = []
    for p in products:
        used = sorted({ci.branch.name for ci in p.catalog_items.all() if ci.is_active})
        out.append((p, ", ".join(used)))
    out.sort(key=lambda t: tr_sort_key(t[0].name))
    return out


def _parse_bulk(text):
    """Her satır: "ÜRÜN ADI" veya "ÜRÜN ADI ; birim"."""
    labels = {v.lower(): k for k, v in UNIT_CHOICES}
    labels.update({k: k for k in UNITS})
    out, errors = [], []
    for n, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not line:
            continue
        name, _, unit = line.partition(";")
        name, unit = name.strip(), unit.strip().lower()
        if not name:
            errors.append(f"{n}. satırda ürün adı yok.")
            continue
        code = labels.get(unit) if unit else None
        if unit and not code:
            errors.append(f"{n}. satır: “{unit}” tanınmayan birim (kg, g, adet, bağ, demet, kasa, paket, kutu).")
            continue
        out.append((name[:120], code))
    return out, errors


@staff_required
def catalog_edit(request, pk):
    branch = get_object_or_404(Branch, pk=pk)
    errors = []
    if request.method == "POST":
        action = request.POST.get("action", "save")
        if action == "save":
            errors = _save_catalog(request, branch)
            if not errors:
                messages.success(request, "Ürün listesi kaydedildi.")
                return redirect("yonetim_katalog", pk=branch.pk)
        elif action == "add":
            items, errors = _parse_bulk(request.POST.get("bulk", ""))
            default_unit = request.POST.get("default_unit", "kg")
            if default_unit not in UNITS:
                errors.append("Geçersiz varsayılan birim.")
            if not items and not errors:
                errors.append("Eklenecek ürün yazın (her satıra bir ürün).")
            if not errors:
                with transaction.atomic():
                    for name, code in items:
                        add_item(branch, name, code or default_unit, unit_confirmed=True)
                messages.success(request, f"{len(items)} ürün listenin sonuna eklendi.")
                return redirect("yonetim_katalog", pk=branch.pk)
        elif action == "restore":
            item = get_object_or_404(CatalogItem, pk=parse_id(request.POST.get("item")), branch=branch)
            item.is_active = True
            item.save(update_fields=["is_active"])
            messages.success(request, f"“{item.display_name}” listeye geri alındı.")
            return redirect("yonetim_katalog", pk=branch.pk)
        elif action == "move":
            _move(branch, request.POST.get("item"), request.POST.get("dir"))
            return redirect(f"{request.path}#urun-{request.POST.get('item')}")
        elif action == "confirm":
            if not branch.active_items().exists():
                errors.append("Onaylamadan önce listeye en az bir ürün ekleyin.")
            elif branch.unconfirmed_count():
                errors.append("Birimi onaylanmamış ürünler var. Her satırdaki “Birim doğru” kutusunu kontrol edin.")
            else:
                branch.catalog_confirmed_at = timezone.now()
                branch.save(update_fields=["catalog_confirmed_at"])
                messages.success(request, "Liste onaylandı. Müşteri artık bu listeyle sipariş verebilir.")
                return redirect("yonetim_sube", pk=branch.pk)
    return render(
        request,
        "siparis/admin_catalog.html",
        {
            "branch": branch,
            "items": branch.active_items(),
            "archived": branch.items.filter(is_active=False).order_by("display_name"),
            "unit_choices": UNIT_CHOICES,
            "products": _product_choices(),
            "errors": errors,
            "unconfirmed": branch.unconfirmed_count(),
        },
    )


def _move(branch, item_id, direction):
    items = list(branch.active_items())
    idx = next((i for i, it in enumerate(items) if str(it.pk) == str(item_id)), None)
    if idx is None:
        raise Http404
    j = idx - 1 if direction == "up" else idx + 1
    if 0 <= j < len(items):
        items[idx], items[j] = items[j], items[idx]
    with transaction.atomic():
        for pos, it in enumerate(items, start=1):
            if it.position != pos:
                CatalogItem.objects.filter(pk=it.pk).update(position=pos)


@transaction.atomic
def _save_catalog(request, branch):
    errors = []
    items = list(branch.active_items())
    product_ids = set(Product.objects.filter(merged_into__isnull=True).values_list("pk", flat=True))
    positions = []
    for it in items:
        p = request.POST
        name = p.get(f"name_{it.pk}", it.display_name).strip()
        unit = p.get(f"unit_{it.pk}", it.unit)
        if not name:
            errors.append(f"{it.position}. sıradaki ürünün adı boş olamaz.")
            continue
        if unit not in UNITS:
            errors.append(f"“{name}” için geçersiz birim.")
            continue
        try:
            pos = int(p.get(f"pos_{it.pk}", it.position))
        except ValueError:
            errors.append(f"“{name}” için sıra numarası sayı olmalı.")
            continue
        if p.get(f"remove_{it.pk}"):
            it.is_active = False
            it.save(update_fields=["is_active"])
            continue
        confirmed = bool(p.get(f"confirm_{it.pk}")) or unit != it.unit
        it.display_name, it.unit, it.unit_confirmed = name, unit, confirmed
        it.save(update_fields=["display_name", "unit", "unit_confirmed"])
        prod = parse_id(p.get(f"product_{it.pk}", ""))
        if prod is not None and prod != it.product_id and prod in product_ids:
            map_item_to_product(it, Product.objects.get(pk=prod))
        positions.append((pos, it.position, it.pk))
    if errors:
        transaction.set_rollback(True)
        return errors
    positions.sort()
    for new_pos, (_, _, pk) in enumerate(positions, start=1):
        CatalogItem.objects.filter(pk=pk).update(position=new_pos)
    return []


# --- Ortak ürün listesi ---------------------------------------------------------

@staff_required
def products(request):
    errors = []
    if request.method == "POST":
        action = request.POST.get("action")
        if action == "add":
            entries, errors = parse_lines(request.POST.get("lines", ""))
            unit = request.POST.get("unit", "kg")
            if unit not in UNITS:
                errors.append("Geçersiz birim.")
            if not entries and not errors:
                errors.append("Eklenecek ürünün adını yazın.")
            if not errors:
                n = add_standard(entries, default_unit=unit)
                skipped = len(entries) - n
                msg = f"{n} ürün eklendi; tüm müşterilerin listesinde görünüyor."
                if skipped:
                    msg += f" {skipped} ürün zaten listede olduğu için atlandı."
                messages.success(request, msg)
                return redirect("yonetim_urunler")
        elif action == "save":
            removed = 0
            items = list(standard_products())
            order = []
            for p in items:
                if request.POST.get(f"remove_{p.pk}"):
                    remove_standard(p)
                    removed += 1
                    continue
                name = request.POST.get(f"name_{p.pk}", p.name).strip()[:120] or p.name
                unit = request.POST.get(f"unit_{p.pk}", p.unit)
                unit = unit if unit in UNITS else p.unit
                try:
                    pos = int(request.POST.get(f"pos_{p.pk}", p.position))
                except ValueError:
                    pos = p.position
                order.append((pos, p.position, p, name, unit))
            order.sort(key=lambda t: (t[0], t[1]))
            for new_pos, (_, _, p, name, unit) in enumerate(order, start=1):
                if (p.name, p.unit, p.position) != (name, unit, new_pos):
                    update_standard(p, name=name, unit=unit, position=new_pos)
            messages.success(request, "Ürün listesi kaydedildi." + (f" {removed} ürün çıkarıldı." if removed else ""))
            return redirect("yonetim_urunler")
    items = list(standard_products())
    return render(
        request,
        "siparis/admin_products.html",
        {
            "items": items,
            "unit_choices": UNIT_CHOICES,
            "errors": errors,
            "customer_count": Branch.objects.filter(awaiting_approval=False).count(),
        },
    )

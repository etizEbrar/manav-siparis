"""Manav yönetim ekranları."""

from collections import defaultdict
from datetime import date, timedelta
from urllib.parse import parse_qsl, urlencode, urlparse

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Count, Max, Q
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from . import excel
from .access import staff_required
from .musteri import PASSWORD_ERRORS, check_customer, clean_name, create_customer, name_taken
from .catalog import (
    add_item, add_standard, give_standard_list, map_item_to_product, parse_lines,
    remove_standard, standard_products, update_standard_many,
)
from .models import Branch, CatalogItem, Order, OrderLine, Product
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
    qs = Order.objects.all()
    if f["sube"]:
        qs = qs.filter(branch_id=int(f["sube"]))
    if f["tarih"]:
        qs = qs.filter(delivery_date=_parse_date(f["tarih"]))
    if f["durum"]:
        qs = qs.filter(status=f["durum"])
    if f["liste"] == "teslim":
        orders = list(qs.filter(status=Order.Status.TESLIM).order_by("-status_changed_at", "-id")[:100])
    else:
        orders = list(qs.exclude(status=Order.Status.TESLIM).order_by("created_at", "id")[:300])
    # Ürün sayısı yalnızca listelenen siparişler için sayılır: tüm geçmişi gruplamak (Count + LIMIT)
    # teslim edilen sipariş biriktikçe her 10 saniyelik yoklamayı yavaşlatıyordu.
    counts = dict(
        OrderLine.objects.filter(order__in=[o.pk for o in orders])
        .order_by().values("order").annotate(n=Count("id")).values_list("order", "n")
    )
    for o in orders:
        o.line_count = counts.get(o.pk, 0)
    # Aynı restoranın aynı teslim günü için birden çok bekleyen siparişi varsa işaretle: ek sipariş
    # ayrı satırda görünür, manav ilkini gönderip ikincisini unutmasın.
    multi = {
        (r["branch_id"], r["delivery_date"]): r["n"]
        for r in Order.objects.exclude(status=Order.Status.TESLIM)
        .values("branch_id", "delivery_date").annotate(n=Count("id")).filter(n__gt=1)
    }
    for o in orders:
        o.ayni_gun = 1 if o.status == Order.Status.TESLIM else multi.get((o.branch_id, o.delivery_date), 1)
    return orders


def _dashboard_ctx(request, selected=None, rows_only=False):
    """rows_only: yoklama yalnızca soldaki listeyi çizer; seçili fiş ve süzgeç seçenekleri gerekmez."""
    f = _filters(request)
    orders = _queue(f)
    selected_id = selected.pk if selected is not None else None
    if selected_id is None:
        selected_id = parse_id(request.GET.get("siparis", ""))  # "²" gibi değerler 500 vermesin
    if selected_id is None and orders and f["liste"] == "bekleyen" and "bos" not in request.GET:
        selected_id = orders[0].pk  # sayfa açılınca sıradaki ilk sipariş hazır gelsin
    base_qs = {k: v for k, v in f.items() if v and not (k == "liste" and v == "bekleyen")}
    counts = Order.objects.exclude(status=Order.Status.TESLIM).aggregate(
        waiting=Count("id"), new=Count("id", filter=Q(status=Order.Status.YENI))
    )
    ctx = {
        "orders": orders,
        "selected_id": selected_id,
        "filters": f,
        "filter_qs": urlencode(base_qs),
        "filters_on": bool(f["sube"] or f["tarih"] or f["durum"]),
        "new_count": counts["new"],
        "waiting_count": counts["waiting"],
    }
    if rows_only:
        return ctx
    if selected is None and selected_id is not None:
        selected = Order.objects.prefetch_related("lines").filter(pk=selected_id).first()
    kardesler = []
    if selected is not None and selected.status != Order.Status.TESLIM:
        kardesler = list(
            Order.objects.filter(branch_id=selected.branch_id, delivery_date=selected.delivery_date)
            .exclude(status=Order.Status.TESLIM).exclude(pk=selected.pk).order_by("created_at")
        )
    ctx["kardesler"] = kardesler
    today = today_istanbul()
    ctx.update({
        "selected": selected,
        "branches": sorted(Branch.objects.filter(awaiting_approval=False), key=lambda b: tr_sort_key(b.name)),
        "statuses": Order.Status.choices,
        "today": today,
        "tomorrow": today + timedelta(days=1),
        "now": timezone.localtime(),
        "pending_signups": Branch.objects.filter(awaiting_approval=True).count(),
    })
    return ctx


@staff_required
def dashboard(request):
    return render(request, "siparis/admin_dashboard.html", _dashboard_ctx(request))


@staff_required
def dashboard_rows(request):
    """Yoklama (polling) uç noktası: yalnızca soldaki sıra listesini döndürür."""
    return render(request, "siparis/_admin_order_rows.html", _dashboard_ctx(request, rows_only=True))


@staff_required
def order_slip(request, pk):
    """Bir siparişin fişi: siparişler ekranında o sipariş seçili olarak açılır."""
    order = get_object_or_404(Order.objects.prefetch_related("lines"), pk=pk)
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
            messages.success(
                request,
                f"{order.branch_name} (No {order.number}) teslim edildi; listeden çıktı. Yanlışlıkla bastıysanız "
                "“Teslim edilenler”den siparişi açıp durumunu geri alabilirsiniz.",
            )
    nxt = request.POST.get("next", "")
    if not url_has_allowed_host_and_scheme(nxt, allowed_hosts={request.get_host()}):
        nxt = ""
    if status == Order.Status.TESLIM:
        # Teslim edilen sıradan çıkar; sıradaki ilk sipariş açılsın. Süzgeç açıksa (ör. yalnızca
        # yarının siparişleri) korunur; yoksa sıradaki, süzgecin dışındaki bir sipariş olurdu.
        kept = [(k, v) for k, v in parse_qsl(urlparse(nxt).query) if k in ("sube", "tarih", "durum")]
        return redirect(reverse("yonetim_panel") + (f"?{urlencode(kept)}" if kept else ""))
    if nxt:
        return redirect(nxt)
    return redirect("yonetim_siparis", pk=order.pk)


def _purchasing_date(request):
    d = _parse_date(request.GET.get("tarih", ""))
    if d:
        return d
    # Mal sabah erken alınır: öğleden önce bugünün teslimatları açılır; öğleden sonra ise
    # restoranlar yarın için sipariş verdiğinden yarının toplamı açılır.
    today = today_istanbul()
    return today if timezone.localtime().hour < 12 else today + timedelta(days=1)


@staff_required
def purchasing(request):
    d = _purchasing_date(request)
    rows = purchasing_rows(d)
    orders = Order.objects.filter(delivery_date=d).order_by("branch_name", "id")
    today = today_istanbul()
    tomorrow = today + timedelta(days=1)
    counts = dict(
        Order.objects.filter(delivery_date__in=[today, tomorrow]).order_by()
        .values_list("delivery_date").annotate(n=Count("id"))
    )
    return render(
        request,
        "siparis/admin_purchasing.html",
        {
            "date": d, "rows": rows, "orders": orders, "today": today, "tomorrow": tomorrow,
            "today_count": counts.get(today, 0), "tomorrow_count": counts.get(tomorrow, 0),
        },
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
            errors.extend(PASSWORD_ERRORS.get(err.code, m) for err, m in zip(e.error_list, e.messages))
    return errors


@staff_required
def branch_list(request):
    if request.method == "POST" and request.POST.get("action") in ("approve", "reject"):
        return _decide_signup(request)
    pending = Branch.objects.filter(awaiting_approval=True).select_related("user").order_by("created_at")
    # Yalnızca tabloda gösterilenler. (Ürün sayılarını da aynı sorguda saymak ürün x sipariş
    # satırlık bir birleştirme yapıyordu; bir yıllık siparişle sayfa ~0,4 sn sürüyordu.)
    # GROUP BY'lı sorguda Django modeldeki sıralamayı kullanmaz: liste karışık geliyordu.
    # Türk alfabesine göre (Ç, C'den sonra; Ş, S'den sonra) burada sıralanır.
    branches = sorted(
        Branch.objects.filter(awaiting_approval=False).select_related("user").annotate(
            order_count=Count("orders"),
            last_order=Max("orders__created_at"),
        ),
        key=lambda b: tr_sort_key(b.name),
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
        messages.success(request, f"“{branch.name}” onaylandı; artık sipariş verebilir. Restorana haber verin "
                                  f"(kullanıcı adı: {branch.user.username}, şifresi kayıtta kendi belirlediği).")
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
                    ("Şifre kaydedildi ve giriş açıldı." if opened else "Yeni şifre kaydedildi.")
                    + f" Kullanıcı adı: {user.username} · Şifre: {p1} — bu bilgileri restorana iletin.",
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
    """Satırlardaki "Ortak ürün" seçenekleri: (ürün, yanında yazacak açıklama).

    Ortak listedeki ürünü herkes kullanır; yanına tüm müşterilerin adını yazmak (her satırın her
    seçeneğinde 35 ad) sayfayı 2 MB yapıyordu. Onlara "ortak liste" yazılır; müşteriye özel
    ürünlerin yanında ise onu kullanan müşteriler yazar.
    """
    products = list(Product.objects.filter(merged_into__isnull=True))
    used = defaultdict(set)
    for product_id, branch_name in CatalogItem.objects.filter(
        is_active=True, product__in_standard_list=False, product__merged_into__isnull=True
    ).values_list("product_id", "branch__name"):
        used[product_id].add(branch_name)
    out = [(p, "ortak liste" if p.in_standard_list else ", ".join(sorted(used[p.pk]))) for p in products]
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
            # Ekleme hatasında yazılanlar kaybolmasın.
            "bulk_text": request.POST.get("bulk", "") if errors and request.POST.get("action") == "add" else "",
            "bulk_unit": request.POST.get("default_unit", "kg") if errors and request.POST.get("action") == "add" else "kg",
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
        if (it.display_name, it.unit, it.unit_confirmed) != (name, unit, confirmed):  # yalnızca değişen satır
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
    for new_pos, (_, old_pos, pk) in enumerate(positions, start=1):
        if new_pos != old_pos:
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
            # Tek işlem: yarıda kesilirse liste yarım kalmasın. Değişen ürünler toplu kaydedilir ve
            # müşterilere toplu yansıtılır (önceden ürün x müşteri başına ayrı sorgu: ~3.700 sorgu).
            with transaction.atomic():
                removed, order, changed = [], [], []
                for p in standard_products():
                    if request.POST.get(f"remove_{p.pk}"):
                        removed.append(p)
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
                        p.name, p.unit, p.position = name, unit, new_pos
                        changed.append(p)
                if removed:
                    remove_standard(removed)
                if changed:
                    update_standard_many(changed)
            n = len(removed)
            messages.success(request, "Ürün listesi kaydedildi." + (f" {n} ürün çıkarıldı." if n else ""))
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
            # Hata olursa yazılanlar kaybolmasın (bir satırdaki yanlış birim yüzünden hepsi silinmesin).
            "add_text": request.POST.get("lines", "") if errors else "",
            "add_unit": request.POST.get("unit", "kg") if errors else "kg",
        },
    )

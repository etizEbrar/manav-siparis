"""Şube (restoran) ekranları. Şube kimliği yalnızca oturumdan gelir."""

from datetime import timedelta

from django.contrib import messages
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods

from .access import branch_required
from .models import Order
from .services import (
    MAX_DAYS_AHEAD,
    big_quantity_warnings,
    build_repeat_draft,
    create_order_idempotent,
    new_key,
    parse_id,
    parse_order_post,
    today_istanbul,
)


def _rows(branch, values=None, errors=None, flags=None):
    values, errors, flags = values or {}, errors or {}, flags or {}
    return [
        {
            "item": item,
            "value": values.get(item.pk, ""),
            "error": errors.get(item.pk, ""),
            "flag": flags.get(item.pk, ""),
        }
        for item in branch.active_items()
    ]


def _form_context(branch, **kw):
    today = today_istanbul()
    ctx = {
        "branch": branch,
        "today": today,
        "tomorrow": today + timedelta(days=1),
        "day_after": today + timedelta(days=2),
        "max_date": today + timedelta(days=MAX_DAYS_AHEAD),
        "has_previous": branch.orders.exists(),
    }
    ctx.update(kw)
    return ctx


def _blocked(request, branch):
    return render(request, "siparis/branch_blocked.html", {"branch": branch}, status=200)


@branch_required
@require_http_methods(["GET", "POST"])
def order_new(request):
    branch = request.branch
    if not branch.catalog_confirmed or not branch.active_items().exists():
        return _blocked(request, branch)

    if request.method == "GET":
        return render(
            request,
            "siparis/order_form.html",
            _form_context(branch, rows=_rows(branch), key=new_key(), delivery_raw="", note="", restore_draft=True),
        )

    step = request.POST.get("step", "review")
    res = parse_order_post(branch, request.POST)
    repeated_from = None
    rf = parse_id(request.POST.get("repeated_from", ""))
    if rf is not None:
        # Yalnızca bu şubenin kendi siparişi kaynak olabilir.
        repeated_from = Order.objects.filter(pk=rf, branch=branch).first()
    wants_json = "application/json" in request.headers.get("Accept", "")

    def form_again(show_errors=True, status=200):
        return render(
            request,
            "siparis/order_form.html",
            _form_context(
                branch,
                rows=_rows(branch, res.values, res.errors if show_errors else {}),
                key=res.key or new_key(),
                delivery_raw=res.delivery_raw,
                date_error=res.date_error if show_errors else "",
                general_errors=res.general_errors if show_errors else [],
                note=res.note,
                repeated_from=repeated_from,
                restore_draft=False,
            ),
            status=status,
        )

    if step == "edit":
        return form_again(show_errors=False)
    if not res.ok:
        if wants_json:
            return JsonResponse({"ok": False}, status=400)
        return form_again(status=400)
    if step == "review":
        return render(
            request,
            "siparis/order_review.html",
            _form_context(branch, res=res, values=res.values, repeated_from=repeated_from,
                          warnings=big_quantity_warnings(res.lines)),
        )

    order, created, differs = create_order_idempotent(branch, request.user, res, repeated_from=repeated_from)
    url = reverse("siparis_detay", args=[order.pk])
    if created:
        url += "?gonderildi=1"
    else:
        url += "?tekrar=1" + ("&fark=1" if differs else "")
    if wants_json:
        return JsonResponse({"ok": True, "redirect": url, "created": created, "number": order.number})
    return redirect(url)


@branch_required
def order_repeat(request):
    branch = request.branch
    if not branch.catalog_confirmed:
        return _blocked(request, branch)
    draft = build_repeat_draft(branch)
    if draft is None:
        messages.info(request, "Henüz tekrarlanacak bir siparişiniz yok.")
        return redirect("siparis_yeni")
    return render(
        request,
        "siparis/order_form.html",
        _form_context(
            branch,
            rows=_rows(branch, draft.values, flags=draft.flags),
            key=new_key(),  # Bilerek yeni anahtar: tekrar = yeni sipariş taslağı.
            delivery_raw="",
            note="",
            repeat=draft,
            repeated_from=draft.source,
            restore_draft=False,
        ),
    )


@branch_required
def order_detail(request, pk):
    order = get_object_or_404(Order.objects.prefetch_related("lines"), pk=pk, branch=request.branch)
    return render(
        request,
        "siparis/branch_order_detail.html",
        {
            "order": order,
            "is_retry": request.GET.get("tekrar") == "1",
            "differs": request.GET.get("fark") == "1",
            "just_sent": "gonderildi" in request.GET or request.GET.get("tekrar") == "1",
        },
    )


@branch_required
def order_history(request):
    orders = request.branch.orders.prefetch_related("lines")[:50]
    return render(request, "siparis/branch_history.html", {"orders": orders, "branch": request.branch})

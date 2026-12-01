from django.shortcuts import render


def forbidden(request, exception=None):
    return render(request, "siparis/error.html", {"title": "Erişim yok", "message": "Bu sayfayı görme yetkiniz yok."}, status=403)


def not_found(request, exception=None):
    return render(request, "siparis/error.html", {"title": "Bulunamadı", "message": "Aradığınız sayfa ya da sipariş bulunamadı."}, status=404)


def csrf_failure(request, reason=""):
    return render(
        request,
        "siparis/error.html",
        {
            "title": "Sayfanın süresi doldu",
            "message": "Güvenlik için bu sayfa yenilenmeli. Geri dönüp sayfayı yenileyin ve işlemi tekrar yapın. "
            "Yazdıklarınız sipariş ekranındaysa telefonunuzda saklanır, kaybolmaz.",
        },
        status=403,
    )

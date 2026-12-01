from django.shortcuts import render


def forbidden(request, exception=None):
    return render(request, "siparis/error.html", {"title": "Erişim yok", "message": "Bu sayfayı görme yetkiniz yok."}, status=403)


def not_found(request, exception=None):
    return render(request, "siparis/error.html", {"title": "Bulunamadı", "message": "Aradığınız sayfa ya da sipariş bulunamadı."}, status=404)

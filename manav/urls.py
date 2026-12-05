from django.contrib import admin
from django.contrib.auth import views as auth_views
from django.urls import path

from siparis import views, views_admin as ya, views_branch as yb

urlpatterns = [
    path("", views.yonlendir, name="yonlendir"),
    path("giris/", views.GirisView.as_view(), name="giris"),
    path("cikis/", auth_views.LogoutView.as_view(), name="cikis"),
    path("kayit/", views.kayit, name="kayit"),
    path("saglik/", views.saglik, name="saglik"),
    path("favicon.ico", views.favicon),
    # Şube
    path("siparis/", yb.order_new, name="siparis_yeni"),
    path("siparis/tekrarla/", yb.order_repeat, name="siparis_tekrarla"),
    path("siparis/gecmis/", yb.order_history, name="siparis_gecmis"),
    path("siparis/<int:pk>/", yb.order_detail, name="siparis_detay"),
    # Manav yönetimi
    path("yonetim/", ya.dashboard, name="yonetim_panel"),
    path("yonetim/siparis-satirlari/", ya.dashboard_rows, name="yonetim_satirlar"),
    path("yonetim/siparis/<int:pk>/", ya.order_slip, name="yonetim_siparis"),
    path("yonetim/siparis/<int:pk>/excel/", ya.order_slip_xlsx, name="yonetim_siparis_excel"),
    path("yonetim/siparis/<int:pk>/durum/", ya.order_status, name="yonetim_siparis_durum"),
    path("yonetim/satin-alma/", ya.purchasing, name="yonetim_satin_alma"),
    path("yonetim/satin-alma/excel/", ya.purchasing_xlsx, name="yonetim_satin_alma_excel"),
    path("yonetim/fisler/excel/", ya.daily_slips_xlsx, name="yonetim_fisler_excel"),
    path("yonetim/subeler/", ya.branch_list, name="yonetim_subeler"),
    path("yonetim/subeler/<int:pk>/", ya.branch_detail, name="yonetim_sube"),
    path("yonetim/subeler/<int:pk>/katalog/", ya.catalog_edit, name="yonetim_katalog"),
    path("yonetim/urunler/", ya.products, name="yonetim_urunler"),
    path("django-yonetim/", admin.site.urls),
]

handler403 = "siparis.errors.forbidden"
handler404 = "siparis.errors.not_found"

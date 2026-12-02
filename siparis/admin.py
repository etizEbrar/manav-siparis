from django.contrib import admin

from .access import staff_required
from .models import Branch, CatalogItem, Order, OrderLine, Product

admin.site.site_header = "Manav sipariş – teknik yönetim"
# Teknik yönetimin kendi giriş formunda hatalı deneme kilidi yok; yönetici şifresi orada sınırsız
# denenebiliyordu. Giriş /giris/ üzerinden yapılır (5 hatalı denemede 15 dk kilit). Giriş yapmış
# manav yöneticisi doğrudan panele geçer, müşteri hesabı "Erişim yok" sayfası görür.
admin.site.login = staff_required(admin.site.login)


class LineInline(admin.TabularInline):
    model = OrderLine
    extra = 0
    readonly_fields = ["product_name", "unit", "quantity", "product", "catalog_item", "position"]
    can_delete = False


@admin.register(Order)
class OrderAdmin(admin.ModelAdmin):
    list_display = ["id", "branch_name", "delivery_date", "status", "created_at"]
    list_filter = ["status", "branch"]
    inlines = [LineInline]
    readonly_fields = ["branch", "branch_name", "idempotency_key", "created_by", "repeated_from"]


admin.site.register(Branch)
admin.site.register(CatalogItem)
admin.site.register(Product)

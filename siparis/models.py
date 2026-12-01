from django.conf import settings
from django.db import models
from django.utils import timezone

from .units import UNIT_CHOICES, unit_label


class Product(models.Model):
    """Şubelerden bağımsız, kalıcı ürün kimliği. Satın alma listesi bununla toplanır."""

    name = models.CharField("Ortak ürün adı", max_length=120)
    # Yönetici bu ürünü başka bir ürünle eşleştirdiğinde eski kimlik yeniye yönlendirilir;
    # böylece eski sipariş satırları da satın alma listesinde doğru ürünle toplanır.
    merged_into = models.ForeignKey("self", on_delete=models.PROTECT, null=True, blank=True, related_name="merged")
    # Ortak ürün listesi: tüm müşterilere aynı anda eklenir/çıkarılır.
    in_standard_list = models.BooleanField("Ortak listede", default=False)
    unit = models.CharField("Birim", max_length=10, choices=UNIT_CHOICES, default="kg")
    position = models.PositiveIntegerField("Sıra", default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name", "id"]
        verbose_name = "ortak ürün"
        verbose_name_plural = "ortak ürünler"

    def __str__(self):
        return self.name

    def resolved(self):
        p, seen = self, set()
        while p.merged_into_id and p.pk not in seen:
            seen.add(p.pk)
            p = p.merged_into
        return p


class ProductDistinction(models.Model):
    """Adları benzese de yöneticinin 'farklı ürün' dediği çiftler (öneri bir daha gösterilmez)."""

    product_a = models.ForeignKey(Product, on_delete=models.CASCADE, related_name="+")
    product_b = models.ForeignKey(Product, on_delete=models.CASCADE, related_name="+")

    class Meta:
        unique_together = [("product_a", "product_b")]


class Branch(models.Model):
    name = models.CharField("Şube adı", max_length=120, unique=True)
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="branch")
    catalog_confirmed_at = models.DateTimeField("Katalog onay zamanı", null=True, blank=True)
    review_note = models.TextField("Yönetici notu", blank=True)
    phone = models.CharField("Telefon", max_length=20, blank=True)
    # Kendisi kayıt olan restoran, manav onaylayana kadar giriş yapamaz.
    awaiting_approval = models.BooleanField("Onay bekliyor", default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name"]
        verbose_name = "şube"
        verbose_name_plural = "şubeler"

    def __str__(self):
        return self.name

    @property
    def catalog_confirmed(self):
        return self.catalog_confirmed_at is not None

    @property
    def is_active(self):
        return self.user.is_active

    def active_items(self):
        return self.items.filter(is_active=True).select_related("product").order_by("position", "id")

    def unconfirmed_count(self):
        return self.items.filter(is_active=True, unit_confirmed=False).count()


class CatalogItem(models.Model):
    branch = models.ForeignKey(Branch, on_delete=models.CASCADE, related_name="items")
    display_name = models.CharField("Şubedeki ürün adı", max_length=120)
    unit = models.CharField("Birim", max_length=10, choices=UNIT_CHOICES)
    unit_confirmed = models.BooleanField("Birim onaylandı", default=True)
    position = models.PositiveIntegerField("Sıra", default=0)
    product = models.ForeignKey(Product, on_delete=models.PROTECT, related_name="catalog_items")
    is_active = models.BooleanField("Listede", default=True)
    review_note = models.CharField("İnceleme notu", max_length=255, blank=True)

    class Meta:
        ordering = ["branch", "position", "id"]
        verbose_name = "katalog ürünü"
        verbose_name_plural = "katalog ürünleri"

    def __str__(self):
        return f"{self.branch.name} · {self.display_name}"

    @property
    def unit_label(self):
        return unit_label(self.unit)


class Order(models.Model):
    class Status(models.TextChoices):
        YENI = "yeni", "Yeni"
        HAZIRLANIYOR = "hazirlaniyor", "Hazırlanıyor"
        HAZIR = "hazir", "Hazır"
        TESLIM = "teslim", "Teslim edildi"

    branch = models.ForeignKey(Branch, on_delete=models.PROTECT, related_name="orders")
    branch_name = models.CharField("Şube adı (sipariş anındaki)", max_length=120)
    delivery_date = models.DateField("Teslim tarihi", db_index=True)
    note = models.TextField("Sipariş notu", blank=True)
    status = models.CharField("Durum", max_length=20, choices=Status.choices, default=Status.YENI, db_index=True)
    created_at = models.DateTimeField("Gönderilme zamanı", default=timezone.now, db_index=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+")
    idempotency_key = models.CharField(max_length=64)
    repeated_from = models.ForeignKey("self", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    status_changed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        constraints = [
            models.UniqueConstraint(fields=["branch", "idempotency_key"], name="siparis_tekil_gonderim"),
        ]
        verbose_name = "sipariş"
        verbose_name_plural = "siparişler"

    def __str__(self):
        return f"Sipariş {self.number} · {self.branch_name}"

    @property
    def number(self):
        return f"{self.pk:05d}" if self.pk else ""


class OrderLine(models.Model):
    """Sipariş anının kopyası: ad ve birim burada saklanır, katalog değişse de değişmez."""

    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name="lines")
    position = models.PositiveIntegerField(default=0)
    catalog_item = models.ForeignKey(CatalogItem, on_delete=models.SET_NULL, null=True, related_name="+")
    product = models.ForeignKey(Product, on_delete=models.PROTECT, related_name="+")
    product_name = models.CharField("Ürün adı (sipariş anındaki)", max_length=120)
    unit = models.CharField("Birim (sipariş anındaki)", max_length=10, choices=UNIT_CHOICES)
    quantity = models.DecimalField("Miktar", max_digits=10, decimal_places=3)

    class Meta:
        ordering = ["position", "id"]

    @property
    def unit_label(self):
        return unit_label(self.unit)


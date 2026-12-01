from django.core.management.base import BaseCommand
from django.db import transaction

from siparis.catalog import add_standard
from siparis.models import Product
from siparis.seed_data import STANDARD_LIST


class Command(BaseCommand):
    help = "50 ürünlük örnek ortak ürün listesini kurar (müşteri ya da sipariş oluşturmaz)."

    @transaction.atomic
    def handle(self, *args, **options):
        if Product.objects.exists():
            # Liste daha önce kurulmuş (manav ürünleri sonradan çıkarmış olabilir): dokunma.
            self.stdout.write("Ürün listesi daha önce kurulmuş, dokunulmadı.")
            return
        n = add_standard([(name, "kg") for name in STANDARD_LIST])
        self.stdout.write(self.style.SUCCESS(f"Örnek ürün listesi kuruldu: {n} ürün (hepsi kg). Müşteri listesi boş."))

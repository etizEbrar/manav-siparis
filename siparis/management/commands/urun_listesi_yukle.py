"""Ortak ürün listesini siparis/data/urun_listesi.json dosyasından yükler.

Yeni bir sunucuya taşınırken ürün listesini tek komutla geri kurmak için:
    python manage.py urun_listesi_yukle
Listede zaten olan ürünler atlanır; komut tekrar çalıştırılabilir.
"""

import json
from pathlib import Path

from django.core.management.base import BaseCommand

from siparis.catalog import add_standard
from siparis.units import UNITS

LISTE = Path(__file__).resolve().parents[2] / "data" / "urun_listesi.json"


class Command(BaseCommand):
    help = "Ortak ürün listesini kayıtlı dosyadan yükler (var olanları atlar)."

    def handle(self, *args, **options):
        entries = [(u["ad"], u["birim"]) for u in json.loads(LISTE.read_text(encoding="utf-8"))]
        bad = [n for n, b in entries if b not in UNITS]
        if bad:
            raise SystemExit(f"Tanınmayan birim: {', '.join(bad)}")
        added = add_standard(entries)
        self.stdout.write(f"{added} ürün eklendi ({len(entries) - added} zaten listedeydi).")

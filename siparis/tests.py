from contextlib import contextmanager
from datetime import timedelta
from decimal import Decimal
from io import BytesIO, StringIO
from pathlib import Path
import re
import uuid

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.db import connection
from django.test import Client, TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from openpyxl import load_workbook

from .catalog import add_item, add_standard, give_standard_list, map_item_to_product, standard_products
from .models import Branch, CatalogItem, Order
from .services import create_order_idempotent, parse_order_post, purchasing_rows, tr_sort_key
from .musteri import create_customer
from .units import QuantityError, format_quantity, normalize_name, parse_quantity

User = get_user_model()
PASSWORD = "Sebze-Sifresi-2026"


class QuantityParsingTests(TestCase):
    def test_turkish_decimals(self):
        self.assertEqual(parse_quantity("1,5", "kg"), Decimal("1.5"))
        self.assertEqual(parse_quantity("0,500", "kg"), Decimal("0.5"))
        self.assertEqual(parse_quantity("1.5", "kg"), Decimal("1.5"))
        self.assertEqual(parse_quantity(" 3 ", "adet"), Decimal("3"))
        self.assertIsNone(parse_quantity("", "kg"))

    def test_rejections(self):
        for raw, unit in [("-1", "kg"), ("abc", "kg"), ("1,5", "adet"), ("1,2345", "kg"), ("1,,5", "kg"), ("1.000,5", "kg"), ("10000", "kg")]:
            with self.assertRaises(QuantityError, msg=raw):
                parse_quantity(raw, unit)

    def test_format(self):
        self.assertEqual(format_quantity(Decimal("1.500")), "1,5")
        self.assertEqual(format_quantity(Decimal("4.000")), "4")
        self.assertEqual(format_quantity(Decimal("1250")), "1.250")


class Base(TestCase):
    def setUp(self):
        call_command("ornek_subeleri_kur", stdout=StringIO())
        self.admin = User.objects.create_user("manav", password=PASSWORD, is_staff=True)
        self.fis = create_customer({"name": "Fişekhane", "phone": "", "username": "fisekhane", "password": PASSWORD}, approved=True)
        self.sushi = create_customer({"name": "Nişantaşı Sushico", "phone": "", "username": "nisantasi-sushico", "password": PASSWORD}, approved=True)
        # Ortak listede olmayan, "adet" ile satılan müşteriye özel bir ürün (tam sayı kuralı için).
        add_item(self.fis, "Salata", "adet")
        self.c_fis, self.c_sushi, self.c_admin = Client(), Client(), Client()
        self.assertTrue(self.c_fis.login(username="fisekhane", password=PASSWORD))
        self.assertTrue(self.c_sushi.login(username="nisantasi-sushico", password=PASSWORD))
        self.assertTrue(self.c_admin.login(username="manav", password=PASSWORD))
        self.tomorrow = timezone.localdate() + timedelta(days=1)

    def item(self, branch, name):
        return next(i for i in branch.active_items() if normalize_name(i.display_name) == normalize_name(name))

    def key(self, client):
        html = client.get(reverse("siparis_yeni")).content.decode()
        return re.search(r'name="idempotency_key" value="([0-9a-f]+)"', html).group(1)

    def submit(self, client, quantities, key, date=None, step="submit", **extra):
        data = {"idempotency_key": key, "delivery_date": (date or self.tomorrow).isoformat(), "step": step, "note": "", **extra}
        for it, q in quantities.items():
            data[f"q_{it.pk}"] = q
        return client.post(reverse("siparis_yeni"), data)


class SeedTests(TestCase):
    def test_sample_list_only(self):
        call_command("ornek_subeleri_kur", stdout=StringIO())
        names = [p.name for p in standard_products()]
        self.assertEqual(len(names), 50)
        self.assertEqual(names[:2], ["Muz", "Elma"])
        self.assertTrue(all(p.unit == "kg" for p in standard_products()))
        self.assertFalse(Branch.objects.exists())  # müşteri listesi boş başlar
        self.assertFalse(Order.objects.exists())
        call_command("ornek_subeleri_kur", stdout=StringIO())  # tekrar çalıştırmak çoğaltmaz
        self.assertEqual(standard_products().count(), 50)


class StandardListTests(Base):
    def test_add_remove_rename_reorder_reach_every_customer(self):
        url = reverse("yonetim_urunler")
        self.c_admin.post(url, {"action": "add", "lines": "Yer elması\nMaydanoz ; bağ", "unit": "kg"})
        for b in (self.fis, self.sushi):
            self.assertEqual(self.item(b, "Yer elması").unit, "kg")
        # Maydanoz zaten listede: tekrar eklenmez
        self.assertEqual(standard_products().filter(name="Maydanoz").count(), 1)
        # Yeni müşteri tüm listeyi alır
        self.c_admin.post(reverse("yonetim_subeler"), {"name": "Karaköy", "username": "karakoy", "password": PASSWORD})
        karakoy = Branch.objects.get(name="Karaköy")
        self.assertEqual(karakoy.active_items().count(), 51)
        # Tablo kaydı: ad, birim, sıra, çıkarma
        items = list(standard_products())
        muz, elma = items[0], items[1]
        data = {"action": "save"}
        for i, p in enumerate(items, start=1):
            data[f"pos_{p.pk}"] = str(i)
            data[f"name_{p.pk}"] = p.name
            data[f"unit_{p.pk}"] = p.unit
        data[f"name_{muz.pk}"] = "Muz (yerli)"
        data[f"unit_{elma.pk}"] = "adet"
        data[f"pos_{elma.pk}"] = "99"
        data[f"remove_{items[2].pk}"] = "on"
        self.c_admin.post(url, data)
        for b in (self.fis, self.sushi, karakoy):
            names = [i.display_name for i in b.active_items() if i.product.in_standard_list]
            self.assertEqual(names[0], "Muz (yerli)")
            self.assertEqual(names[-1], "Elma")
            self.assertNotIn("Armut", names)
            self.assertEqual(self.item(b, "Elma").unit, "adet")
        self.assertEqual(self.item(self.fis, "Salata").unit, "adet")  # müşteriye özel ürün kalır

    def test_removing_products_keeps_old_orders(self):
        patates = self.item(self.fis, "Patates")
        self.submit(self.c_fis, {patates: "4"}, self.key(self.c_fis))
        order = Order.objects.get()
        data = {"action": "save"}
        for i, p in enumerate(standard_products(), start=1):
            data[f"pos_{p.pk}"] = str(i)
            data[f"name_{p.pk}"] = p.name
            data[f"unit_{p.pk}"] = p.unit
            data[f"remove_{p.pk}"] = "on"  # "Tümü" kutusu hepsini işaretler
        self.c_admin.post(reverse("yonetim_urunler"), data)
        self.assertFalse(standard_products().exists())
        self.assertEqual([i.display_name for i in self.sushi.active_items()], [])
        self.c_admin.post(reverse("yonetim_urunler"), {"action": "add", "lines": "Patates\nMaydanoz ; bağ", "unit": "kg"})
        self.assertEqual([i.display_name for i in self.sushi.active_items()], ["Patates", "Maydanoz"])
        self.assertEqual(order.lines.get().product_name, "Patates")
        self.assertEqual(order.lines.get().quantity, Decimal("4"))
        self.assertNotContains(self.c_admin.get(reverse("yonetim_urunler")), "Listeyi tamamen değiştir")

    def test_kg_fields_open_number_keyboard(self):
        html = self.c_fis.get(reverse("siparis_yeni")).content.decode()
        self.assertEqual(html.count('inputmode="decimal"'), 50)
        self.assertEqual(html.count('inputmode="numeric"'), 1)  # Salata (adet)


class Scenario1BranchOrderAppearsOnDashboard(Base):
    def test_branch_order_shows_branch_name_on_dashboard(self):
        key = self.key(self.c_fis)
        patates = self.item(self.fis, "PATATES")
        limon = self.item(self.fis, "LİMON")
        r = self.submit(self.c_fis, {patates: "4", limon: "1,5"}, key, step="review")
        self.assertContains(r, "Siparişi kontrol edin")
        self.assertContains(r, "1,5")
        r = self.submit(self.c_fis, {patates: "4", limon: "1,5"}, key, branch="Nişantaşı Sushico")
        order = Order.objects.get()
        self.assertRedirects(r, reverse("siparis_detay", args=[order.pk]) + "?gonderildi=1")
        self.assertEqual(order.branch, self.fis)
        self.assertEqual(order.branch_name, "Fişekhane")
        rows = self.c_admin.get(reverse("yonetim_satirlar")).content.decode()
        self.assertIn("Fişekhane", rows)
        self.assertIn(order.number, rows)

    def test_validation_messages_and_values_preserved(self):
        key = self.key(self.c_fis)
        salata = self.item(self.fis, "SALATA")
        patates = self.item(self.fis, "PATATES")
        r = self.submit(self.c_fis, {salata: "1,5", patates: "-2"}, key, step="review")
        self.assertEqual(r.status_code, 400)
        self.assertContains(r, "“adet” için tam sayı girin.", status_code=400)
        self.assertContains(r, "Miktar negatif olamaz.", status_code=400)
        self.assertContains(r, 'value="1,5"', status_code=400)
        r = self.submit(self.c_fis, {}, key, step="review")
        self.assertContains(r, "En az bir ürün için miktar girin.", status_code=400)
        r = self.c_fis.post(reverse("siparis_yeni"), {"idempotency_key": key, "step": "review", f"q_{patates.pk}": "2"})
        self.assertContains(r, "Teslim tarihini seçin.", status_code=400)
        r = self.submit(self.c_fis, {patates: "2"}, key, date=timezone.localdate() - timedelta(days=1), step="review")
        self.assertContains(r, "geçmiş bir gün olamaz", status_code=400)
        self.assertFalse(Order.objects.exists())

    def test_zero_rows_omitted(self):
        key = self.key(self.c_fis)
        self.submit(self.c_fis, {self.item(self.fis, "PATATES"): "4", self.item(self.fis, "MUZ"): "0"}, key)
        self.assertEqual([l.product_name for l in Order.objects.get().lines.all()], ["Patates"])


class Scenario2Isolation(Base):
    def setUp(self):
        super().setUp()
        self.submit(self.c_fis, {self.item(self.fis, "PATATES"): "4"}, self.key(self.c_fis))
        self.order = Order.objects.get()

    def test_other_branch_cannot_view_order(self):
        self.assertEqual(self.c_fis.get(reverse("siparis_detay", args=[self.order.pk])).status_code, 200)
        self.assertEqual(self.c_sushi.get(reverse("siparis_detay", args=[self.order.pk])).status_code, 404)
        self.assertNotContains(self.c_sushi.get(reverse("siparis_gecmis")), self.order.number)

    def test_branch_cannot_open_admin_pages(self):
        for name in ["yonetim_panel", "yonetim_satirlar", "yonetim_satin_alma"]:
            self.assertEqual(self.c_sushi.get(reverse(name)).status_code, 403)
        self.assertEqual(self.c_sushi.get(reverse("yonetim_siparis", args=[self.order.pk])).status_code, 403)
        self.assertEqual(self.c_sushi.get(reverse("yonetim_siparis_excel", args=[self.order.pk])).status_code, 403)

    def test_other_branch_cannot_repeat_order(self):
        r = self.c_sushi.get(reverse("siparis_tekrarla"))
        self.assertRedirects(r, reverse("siparis_yeni"))
        # Başka şubenin siparişini kaynak göstermek de işe yaramaz.
        key = self.key(self.c_sushi)
        self.submit(self.c_sushi, {self.item(self.sushi, "PATATES"): "3"}, key, repeated_from=str(self.order.pk))
        o = Order.objects.get(branch=self.sushi)
        self.assertIsNone(o.repeated_from)

    def test_cannot_submit_under_other_identity(self):
        fis_patates = self.item(self.fis, "PATATES")
        sushi_patates = self.item(self.sushi, "PATATES")
        # Sushico, Fişekhane'nin anahtarını, ürün kimliğini ve adını göndersin.
        r = self.c_sushi.post(
            reverse("siparis_yeni"),
            {
                "idempotency_key": self.order.idempotency_key,
                "delivery_date": self.tomorrow.isoformat(),
                "step": "submit",
                "branch": str(self.fis.pk),
                "branch_name": "Fişekhane",
                f"q_{fis_patates.pk}": "99",
                f"q_{sushi_patates.pk}": "3",
            },
        )
        new = Order.objects.get(branch=self.sushi)
        self.assertRedirects(r, reverse("siparis_detay", args=[new.pk]) + "?gonderildi=1")
        self.assertEqual(new.branch_name, "Nişantaşı Sushico")
        self.assertEqual([(l.product_name, l.quantity) for l in new.lines.all()], [("Patates", Decimal("3.000"))])
        self.assertEqual(Order.objects.filter(branch=self.fis).count(), 1)
        self.assertEqual(self.order.lines.get().quantity, Decimal("4"))

    def test_foreign_items_only_is_rejected(self):
        r = self.submit(self.c_sushi, {self.item(self.fis, "MUZ"): "2"}, self.key(self.c_sushi))
        self.assertEqual(r.status_code, 400)
        self.assertFalse(Order.objects.filter(branch=self.sushi).exists())

    def test_deactivated_branch_loses_access(self):
        self.c_admin.post(reverse("yonetim_sube", args=[self.fis.pk]), {"action": "deactivate"})
        r = self.c_fis.get(reverse("siparis_yeni"))
        self.assertEqual(r.status_code, 302)
        self.assertFalse(Client().login(username="fisekhane", password=PASSWORD))

    def test_password_reset_by_admin(self):
        r = self.c_admin.post(reverse("yonetim_sube", args=[self.fis.pk]), {"action": "password", "password": "Yeni-Sifre-77", "password2": "Yeni-Sifre-77"})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(self.c_fis.get(reverse("siparis_yeni")).status_code, 302)  # eski oturum kapandı
        self.assertTrue(Client().login(username="fisekhane", password="Yeni-Sifre-77"))


class Scenario3Idempotency(Base):
    def test_retry_returns_same_order(self):
        key = self.key(self.c_fis)
        q = {self.item(self.fis, "PATATES"): "4"}
        r1 = self.submit(self.c_fis, q, key)
        r2 = self.submit(self.c_fis, q, key)
        r3 = self.c_fis.post(
            reverse("siparis_yeni"),
            {"idempotency_key": key, "delivery_date": self.tomorrow.isoformat(), "step": "submit", f"q_{self.item(self.fis, 'PATATES').pk}": "4"},
            HTTP_ACCEPT="application/json",
        )
        self.assertEqual(Order.objects.count(), 1)
        order = Order.objects.get()
        self.assertEqual(r1["Location"], reverse("siparis_detay", args=[order.pk]) + "?gonderildi=1")
        self.assertEqual(r2["Location"], reverse("siparis_detay", args=[order.pk]) + "?tekrar=1")
        self.assertEqual(r3.json()["number"], order.number)
        self.assertFalse(r3.json()["created"])
        self.assertContains(self.c_fis.get(r2["Location"]), "zaten kaydedilmişti")

    def test_repeat_creates_new_editable_draft(self):
        patates, kabak, salata = (self.item(self.fis, n) for n in ("PATATES", "KABAK", "SALATA"))
        self.submit(self.c_fis, {patates: "4", kabak: "1,5", salata: "10"}, self.key(self.c_fis), note="Eski not")
        first = Order.objects.get()
        # Katalog değişsin: SALATA kaldırılsın, KABAK birimi adet olsun.
        salata.is_active = False
        salata.save()
        kabak.unit = "adet"
        kabak.save()
        r = self.c_fis.get(reverse("siparis_tekrarla"))
        html = r.content.decode()
        self.assertEqual(Order.objects.count(), 1)  # taslak, sipariş değil
        self.assertIn(f'name="q_{patates.pk}" value="4"', html)
        self.assertIn(f'name="q_{kabak.pk}" value=""', html)
        self.assertIn("Birim değişti", html)
        self.assertIn("Artık listenizde olmayan ürünler", html)
        self.assertIn("Salata", html)
        self.assertIn('name="delivery_date" value=""', html)
        new_key = re.search(r'name="idempotency_key" value="([0-9a-f]+)"', html).group(1)
        self.assertNotEqual(new_key, first.idempotency_key)
        self.submit(self.c_fis, {patates: "4", kabak: "3"}, new_key, repeated_from=str(first.pk))
        self.assertEqual(Order.objects.count(), 2)
        second = Order.objects.exclude(pk=first.pk).get()
        self.assertEqual(second.repeated_from, first)
        self.assertNotEqual(second.pk, first.pk)


class Scenario4Aggregation(Base):
    def test_grams_and_kilograms_sum_and_count_units_stay_separate(self):
        fis_muz = self.item(self.fis, "MUZ")
        sushi_muz = self.item(self.sushi, "MUZ")
        fis_muz.unit = "g"  # bu müşteri muzu gram ile istiyor
        fis_muz.save()
        self.assertEqual(fis_muz.product_id, sushi_muz.product_id)  # ortak listeden: aynı ürün

        # Aynı ürün başka şubede "adet" ile de istensin: ayrı satır kalmalı.
        adet_item = add_item(self.fis, "MUZ (adet)", "adet", product=sushi_muz.product)

        self.submit(self.c_sushi, {sushi_muz: "0,500"}, self.key(self.c_sushi))
        self.submit(self.c_fis, {fis_muz: "500", adet_item: "6"}, self.key(self.c_fis))
        # Başka bir teslim gününe ait sipariş toplama girmemeli.
        self.submit(self.c_sushi, {sushi_muz: "7"}, self.key(self.c_sushi), date=self.tomorrow + timedelta(days=1))

        rows = purchasing_rows(self.tomorrow)
        muz = [r for r in rows if r.product.pk == sushi_muz.product_id]
        by_unit = {r.unit_code: r.total for r in muz}
        self.assertEqual(by_unit, {"kg": Decimal("1.000"), "adet": Decimal("6")})
        self.assertIsInstance(by_unit["kg"], Decimal)

        html = self.c_admin.get(reverse("yonetim_satin_alma") + f"?tarih={self.tomorrow.isoformat()}").content.decode()
        self.assertIn("Fişekhane: 500 g", html)
        self.assertIn("Nişantaşı Sushico: 0,5 kg", html)
        # Şube fişleri kendi miktarını korur.
        fis_order = Order.objects.get(branch=self.fis)
        self.assertEqual(sorted((l.quantity, l.unit) for l in fis_order.lines.all()), [(Decimal("6.000"), "adet"), (Decimal("500.000"), "g")])

    def test_shared_list_aggregates_across_customers(self):
        fis_p, sushi_p = self.item(self.fis, "Patates"), self.item(self.sushi, "Patates")
        self.submit(self.c_fis, {fis_p: "4"}, self.key(self.c_fis))
        self.submit(self.c_sushi, {sushi_p: "3"}, self.key(self.c_sushi))
        rows = [r for r in purchasing_rows(self.tomorrow) if r.product.name == "Patates"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].total, Decimal("7"))

    def test_custom_item_mapped_to_shared_product(self):
        ozel = add_item(self.fis, "PATATES (iri)", "kg")
        self.submit(self.c_fis, {ozel: "2"}, self.key(self.c_fis))
        self.submit(self.c_sushi, {self.item(self.sushi, "Patates"): "3"}, self.key(self.c_sushi))
        map_item_to_product(ozel, self.item(self.sushi, "Patates").product)
        rows = [r for r in purchasing_rows(self.tomorrow) if r.product.name == "Patates"]
        self.assertEqual(rows[0].total, Decimal("5"))


class Scenario5Snapshots(Base):
    def test_catalog_changes_do_not_alter_existing_order_slip_or_excel(self):
        patates = self.item(self.fis, "PATATES")
        self.submit(self.c_fis, {patates: "4"}, self.key(self.c_fis), note="Kapıya bırakın")
        order = Order.objects.get()
        slip_before = self.c_admin.get(reverse("yonetim_siparis", args=[order.pk])).content.decode()
        xlsx_before = self._xlsx_values(order)

        # Katalog ve şube değişiklikleri (yönetici ekranından).
        data = {"action": "save"}
        for i, it in enumerate(self.fis.active_items(), start=1):
            data[f"pos_{it.pk}"] = str(i)
            data[f"name_{it.pk}"] = "PATATES (TAZE)" if it.pk == patates.pk else it.display_name
            data[f"unit_{it.pk}"] = "adet" if it.pk == patates.pk else it.unit
            data[f"confirm_{it.pk}"] = "on"
            data[f"product_{it.pk}"] = str(it.product_id)
        self.c_admin.post(reverse("yonetim_katalog", args=[self.fis.pk]), data)
        patates.refresh_from_db()
        self.assertEqual((patates.display_name, patates.unit), ("PATATES (TAZE)", "adet"))
        self.c_admin.post(reverse("yonetim_sube", args=[self.fis.pk]), {"action": "rename", "name": "Fişekhane Yeni"})
        self.c_admin.post(reverse("yonetim_katalog", args=[self.fis.pk]), {**data, f"remove_{patates.pk}": "on"})

        slip_after = self.c_admin.get(reverse("yonetim_siparis", args=[order.pk])).content.decode()
        slip = lambda s: re.search(r'<article class="fis".*?</article>', s, re.S).group(0)
        self.assertEqual(slip(slip_before), slip(slip_after))
        self.assertIn("FİŞEKHANE", slip_after)
        self.assertIn('<td class="fis-urun">Patates</td>', slip_after)
        self.assertEqual(xlsx_before, self._xlsx_values(order))
        self.assertContains(self.c_fis.get(reverse("siparis_detay", args=[order.pk])), "Kapıya bırakın")

    def _xlsx_values(self, order):
        r = self.c_admin.get(reverse("yonetim_siparis_excel", args=[order.pk]))
        ws = load_workbook(BytesIO(r.content)).active
        return [tuple(c.value for c in row) for row in ws.iter_rows()]


class Scenario6ExcelAndPrint(Base):
    def test_xlsx_numeric_quantities(self):
        items = {self.item(self.fis, "LİMON"): "1,5", self.item(self.fis, "PATATES"): "4", self.item(self.fis, "MUZ"): "0,500"}
        self.submit(self.c_fis, items, self.key(self.c_fis), note="Not satırı")
        order = Order.objects.get()
        r = self.c_admin.get(reverse("yonetim_siparis_excel", args=[order.pk]))
        self.assertEqual(r["Content-Type"], "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        self.assertIn(".xlsx", r["Content-Disposition"])
        ws = load_workbook(BytesIO(r.content)).active
        self.assertEqual(ws["A1"].value, "FİŞEKHANE")
        rows = {row[0].value: row for row in ws.iter_rows() if isinstance(row[1].value, (int, float))}
        self.assertEqual(rows["Limon"][1].value, 1.5)
        self.assertEqual(rows["Patates"][1].value, 4)
        self.assertEqual(rows["Muz"][1].value, 0.5)
        self.assertEqual(rows["Limon"][1].number_format, '0.0" kg"')
        for row in rows.values():
            self.assertEqual(row[1].data_type, "n")
            self.assertIsNone(row[2].value)  # boş işaretleme sütunu
        self.assertTrue(any("Not satırı" in str(c.value) for row in ws.iter_rows() for c in row if c.value))
        # Günün tüm fişleri: her şube ayrı blok, aralarında sayfa sonu
        self.submit(self.c_sushi, {self.item(self.sushi, "PATATES"): "3"}, self.key(self.c_sushi))
        r = self.c_admin.get(reverse("yonetim_fisler_excel") + f"?tarih={self.tomorrow.isoformat()}")
        ws = load_workbook(BytesIO(r.content)).active
        titles = [c.value for c in ws["A"] if c.value in ("FİŞEKHANE", "NİŞANTAŞI SUSHİCO")]
        self.assertEqual(titles, ["FİŞEKHANE", "NİŞANTAŞI SUSHİCO"])
        self.assertEqual(len(ws.row_breaks.brk), 1)
        r = self.c_admin.get(reverse("yonetim_satin_alma_excel") + f"?tarih={self.tomorrow.isoformat()}")
        ws = load_workbook(BytesIO(r.content)).active
        self.assertTrue(any(row[2].data_type == "n" and row[2].value == 1.5 for row in ws.iter_rows(min_row=5)))

    def test_status_change_and_filters(self):
        self.submit(self.c_fis, {self.item(self.fis, "PATATES"): "4"}, self.key(self.c_fis))
        self.submit(self.c_sushi, {self.item(self.sushi, "PATATES"): "3"}, self.key(self.c_sushi))
        o = Order.objects.get(branch=self.fis)
        self.c_admin.post(reverse("yonetim_siparis_durum", args=[o.pk]), {"status": "hazirlaniyor"})
        o.refresh_from_db()
        self.assertEqual(o.get_status_display(), "Hazırlanıyor")
        rows = self.c_admin.get(reverse("yonetim_satirlar") + "?durum=yeni").content.decode()
        self.assertIn("Nişantaşı Sushico", rows)
        self.assertNotIn(">Fişekhane<", rows)
        rows = self.c_admin.get(reverse("yonetim_satirlar") + f"?sube={self.fis.pk}").content.decode()
        self.assertNotIn("Nişantaşı Sushico", rows)
        rows = self.c_admin.get(reverse("yonetim_satirlar") + f"?tarih={(self.tomorrow + timedelta(days=3)).isoformat()}").content.decode()
        self.assertIn("sipariş yok", rows)


class AdminCatalogTests(Base):
    def test_add_rename_reorder_remove(self):
        url = reverse("yonetim_katalog", args=[self.fis.pk])
        self.c_admin.post(url, {"action": "add", "bulk": "BEBEK ROKA ; bağ\nBEBEK HAVUÇ", "default_unit": "adet"})
        names = [(i.display_name, i.unit) for i in self.fis.active_items()]
        self.assertEqual(names[-2:], [("BEBEK ROKA", "bag"), ("BEBEK HAVUÇ", "adet")])
        havuc = self.item(self.fis, "BEBEK HAVUÇ")
        self.c_admin.post(url, {"action": "move", "item": havuc.pk, "dir": "up"})
        self.assertEqual([i.display_name for i in self.fis.active_items()][-2:], ["BEBEK HAVUÇ", "BEBEK ROKA"])
        r = self.c_admin.post(url, {"action": "add", "bulk": "X ; litre"})
        self.assertContains(r, "tanınmayan birim")

    def test_create_branch(self):
        r = self.c_admin.post(reverse("yonetim_subeler"), {"name": "Karaköy", "username": "karakoy", "password": "Kisa"})
        self.assertContains(r, "çok kısa")
        r = self.c_admin.post(reverse("yonetim_subeler"), {"name": "Karaköy", "phone": "0532 111 22 33", "username": "Karaköy", "password": PASSWORD})
        b = Branch.objects.get(name="Karaköy")
        self.assertEqual((b.user.username, b.phone), ("karakoy", "05321112233"))
        self.assertRedirects(r, reverse("yonetim_subeler"))
        self.assertEqual(b.active_items().count(), 50)
        self.assertTrue(Client().login(username="karakoy", password=PASSWORD))


class SecurityTests(Base):
    def setUp(self):
        super().setUp()
        from django.core.cache import cache
        cache.clear()
        self.submit(self.c_fis, {self.item(self.fis, "Patates"): "4"}, self.key(self.c_fis),
                    note='<script>alert(1)</script> =HYPERLINK("http://kotu.example","x")')
        self.order = Order.objects.get()

    def _all_urls(self):
        d = self.tomorrow.isoformat()
        b, o = self.fis.pk, self.order.pk
        customer = ["/siparis/", "/siparis/tekrarla/", "/siparis/gecmis/", f"/siparis/{o}/"]
        admin = ["/yonetim/", "/yonetim/siparis-satirlari/", f"/yonetim/siparis/{o}/", f"/yonetim/siparis/{o}/excel/",
                 f"/yonetim/satin-alma/?tarih={d}", f"/yonetim/satin-alma/excel/?tarih={d}", f"/yonetim/fisler/excel/?tarih={d}",
                 "/yonetim/subeler/", f"/yonetim/subeler/{b}/", f"/yonetim/subeler/{b}/katalog/", "/yonetim/urunler/"]
        return customer, admin

    def test_every_page_requires_the_right_login(self):
        customer, admin = self._all_urls()
        anon = Client()
        for url in customer + admin:
            r = anon.get(url)
            self.assertEqual(r.status_code, 302, url)
            self.assertIn("/giris/", r["Location"], url)
        for url in admin:
            self.assertEqual(self.c_sushi.get(url).status_code, 403, url)
        for url in customer:
            self.assertEqual(self.c_admin.get(url).status_code, 403, url)
        # Müşteri durum değiştiremez, liste düzenleyemez, müşteri ekleyemez
        self.assertEqual(self.c_fis.post(f"/yonetim/siparis/{self.order.pk}/durum/", {"status": "teslim"}).status_code, 403)
        self.assertEqual(self.c_fis.post("/yonetim/urunler/", {"action": "replace", "lines": "x"}).status_code, 403)
        self.assertEqual(self.c_fis.post("/yonetim/subeler/", {"name": "x"}).status_code, 403)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, "yeni")

    def test_login_lockout_after_repeated_failures(self):
        c = Client()
        for _ in range(5):
            r = c.post("/giris/", {"username": "fisekhane", "password": "yanlis-sifre"})
            self.assertEqual(r.status_code, 200)
        r = c.post("/giris/", {"username": "fisekhane", "password": PASSWORD})  # doğru şifre bile kilitli
        self.assertEqual(r.status_code, 429)
        self.assertContains(r, "Çok fazla hatalı deneme", status_code=429)
        self.assertNotIn("_auth_user_id", c.session)
        # Başka bir restoran etkilenmez
        r = c.post("/giris/", {"username": "nisantasi-sushico", "password": PASSWORD})
        self.assertEqual(r.status_code, 302)

    def test_csrf_protection_on_order_submit(self):
        c = Client(enforce_csrf_checks=True)
        c.force_login(self.fis.user)
        r = c.post("/siparis/", {"idempotency_key": "a" * 32, "delivery_date": self.tomorrow.isoformat(), "step": "submit",
                                 f"q_{self.item(self.fis, 'Patates').pk}": "1"})
        self.assertEqual(r.status_code, 403)
        self.assertEqual(Order.objects.count(), 1)

    def test_customer_text_is_escaped_in_pages(self):
        for html in (self.c_admin.get(f"/yonetim/siparis/{self.order.pk}/").content.decode(),
                     self.c_fis.get(f"/siparis/{self.order.pk}/").content.decode()):
            self.assertNotIn("<script>alert(1)</script>", html)
            self.assertIn("&lt;script&gt;", html)

    def test_excel_never_turns_text_into_formulas(self):
        add_standard([("=1+1", "kg")])
        item = self.item(self.fis, "=1+1")
        self.submit(self.c_fis, {item: "2"}, self.key(self.c_fis))
        order = Order.objects.latest("id")
        for url in (f"/yonetim/siparis/{order.pk}/excel/", f"/yonetim/fisler/excel/?tarih={self.tomorrow.isoformat()}",
                    f"/yonetim/satin-alma/excel/?tarih={self.tomorrow.isoformat()}"):
            ws = load_workbook(BytesIO(self.c_admin.get(url).content)).active
            types = {c.data_type for row in ws.iter_rows() for c in row if c.value is not None}
            self.assertNotIn("f", types, url)

    def test_removed_item_is_not_silently_dropped(self):
        muz = self.item(self.fis, "Muz")
        patates = self.item(self.fis, "Patates")
        key = self.key(self.c_fis)
        muz.is_active = False
        muz.save()  # müşteri formu açıkken manav muzu listeden çıkardı
        r = self.submit(self.c_fis, {muz: "2", patates: "1"}, key)
        self.assertContains(r, "Siz sipariş verirken ürün listesi değişti", status_code=400)
        self.assertContains(r, "Muz", status_code=400)
        self.assertEqual(Order.objects.count(), 1)

    def test_big_kg_quantity_warns_but_allows(self):
        key = self.key(self.c_fis)
        muz = self.item(self.fis, "Muz")
        r = self.submit(self.c_fis, {muz: "500"}, key, step="review")
        self.assertContains(r, "500 kg doğru mu? Gram demek istediyseniz 0,5 yazın.")
        r = self.submit(self.c_fis, {muz: "500"}, key)
        self.assertEqual(r.status_code, 302)


class PrintLayoutTests(Base):
    def test_slip_prints_from_top_without_browser_headers(self):
        from pathlib import Path
        self.submit(self.c_fis, {self.item(self.fis, "Patates"): "4"}, self.key(self.c_fis))
        html = self.c_admin.get(reverse("yonetim_siparis", args=[Order.objects.get().pk])).content.decode()
        self.assertIn("/static/siparis/fis.js?v=", html)
        self.assertIn('class="fis-tablo"', html)
        self.assertIn("Hazırlama fişini yazdır", html)
        static = Path(__file__).resolve().parent / "static" / "siparis"
        js = (static / "fis.js").read_text()
        self.assertIn('addEventListener("beforeprint"', js)
        # Kenar boşluğu 0: tarayıcı tarih/adres/"1/1" basamaz. Sabit sayfa boyu yok: sürücü özel boyu
        # tanımayınca fiş kâğıdın ortasına düşüp üstte ve altta uzun boşluk bırakıyordu.
        self.assertIn('"@page { margin: 0; }"', js)
        self.assertNotIn("size:", js)
        css = (static / "app.css").read_text()
        self.assertIn(".fis { width: 74mm;", css)
        self.assertIn("calc(100% - 1px)", css)  # sağ çizgi kâğıttan taşmasın
        self.assertNotIn("80mm auto", css + html)  # geçersiz CSS; tarayıcı yok sayıyordu

    def test_order_form_uses_number_keyboards(self):
        html = self.c_fis.get(reverse("siparis_yeni")).content.decode()
        # type="text" + inputmode: iOS/Android sayı klavyesi açar ve virgül yazılabilir
        # (type="number" bazı telefonlarda virgülü kabul etmez).
        self.assertNotIn('type="number"', html)
        self.assertRegex(html, r'inputmode="decimal"[^>]*data-unit="kg"')
        self.assertIn('type="date"', html)


class SignupTests(Base):
    def setUp(self):
        super().setUp()
        from django.core.cache import cache
        cache.clear()

    def signup(self, client=None, **over):
        data = {"name": "Karaköy Lokantası", "phone": "0532 123 45 67", "username": "Karaköy", "password": "Lahana-2026"}
        data.update(over)
        return (client or Client()).post(reverse("kayit"), data)

    def test_signup_waits_for_approval_then_orders(self):
        r = self.signup()
        self.assertContains(r, "Kaydınız alındı")
        self.assertContains(r, "karakoy")  # Türkçe harfler ve büyük harf sadeleşti
        b = Branch.objects.get(name="Karaköy Lokantası")
        self.assertTrue(b.awaiting_approval)
        self.assertEqual(b.phone, "05321234567")
        self.assertFalse(b.user.is_active)
        # Onaydan önce giriş yok; ama nedenini söyleyen bir mesaj var
        c = Client()
        r = c.post(reverse("giris"), {"username": "karakoy", "password": "Lahana-2026"})
        self.assertContains(r, "manav onayı bekleniyor")
        self.assertNotIn("_auth_user_id", c.session)
        # Yanlış şifreyle bekleyen hesap hakkında bilgi sızmaz
        r = Client().post(reverse("giris"), {"username": "karakoy", "password": "yanlis-sifre-1"})
        self.assertNotContains(r, "onay")
        # Sipariş panelinde ve müşteriler sayfasında görünür
        self.assertContains(self.c_admin.get(reverse("yonetim_panel")), "1 yeni restoran kaydı onay bekliyor")
        page = self.c_admin.get(reverse("yonetim_subeler")).content.decode()
        self.assertIn("Onay bekleyen kayıtlar (1)", page)
        self.assertIn("05321234567", page)
        # Onayla → giriş açılır, ortak listeyi alır, sipariş verebilir
        self.c_admin.post(reverse("yonetim_subeler"), {"action": "approve", "branch": b.pk})
        b.refresh_from_db()
        self.assertFalse(b.awaiting_approval)
        self.assertEqual(b.active_items().count(), 50)
        c = Client()
        self.assertTrue(c.login(username="karakoy", password="Lahana-2026"))
        r = self.submit(c, {self.item(b, "Patates"): "2"}, self.key(c))
        self.assertEqual(r.status_code, 302)
        self.assertEqual(Order.objects.get().branch_name, "Karaköy Lokantası")

    def test_reject_deletes_signup(self):
        self.signup()
        b = Branch.objects.get(name="Karaköy Lokantası")
        self.c_admin.post(reverse("yonetim_subeler"), {"action": "reject", "branch": b.pk})
        self.assertFalse(Branch.objects.filter(pk=b.pk).exists())
        self.assertFalse(User.objects.filter(username="karakoy").exists())

    def test_only_greengrocer_can_approve(self):
        self.signup()
        b = Branch.objects.get(name="Karaköy Lokantası")
        self.assertEqual(self.c_fis.post(reverse("yonetim_subeler"), {"action": "approve", "branch": b.pk}).status_code, 403)
        r = Client().post(reverse("yonetim_subeler"), {"action": "approve", "branch": b.pk})
        self.assertEqual(r.status_code, 302)
        b.refresh_from_db()
        self.assertTrue(b.awaiting_approval)

    def test_validation_messages(self):
        r = self.signup(name="", phone="12", username="a b!", password="123")
        self.assertEqual(r.status_code, 400)
        for msg in ("Restoranın adını yazın.", "Geçerli bir telefon", "Kullanıcı adı 3–30 karakter", "çok kısa"):
            self.assertContains(r, msg, status_code=400)
        r = self.signup(name="fişekhane", username="fisekhane")
        self.assertContains(r, "Bu adla kayıtlı bir restoran var", status_code=400)
        self.assertContains(r, "Bu kullanıcı adı alınmış", status_code=400)
        self.assertContains(r, 'value="fişekhane"', status_code=400)  # yazılanlar kaybolmaz

    def test_bot_trap_and_rate_limit(self):
        r = self.signup(web_sitesi="http://spam.example")
        self.assertContains(r, "Kaydınız alındı")
        self.assertFalse(Branch.objects.filter(name="Karaköy Lokantası").exists())
        from .views import REGISTER_LIMIT_PER_HOUR
        for i in range(REGISTER_LIMIT_PER_HOUR):
            self.signup(name=f"Restoran {i}", username=f"restoran{i}")
        r = self.signup(name="Restoran 99", username="restoran99")
        self.assertContains(r, "Çok fazla kayıt denemesi", status_code=400)
        self.assertEqual(Branch.objects.filter(awaiting_approval=True).count(), REGISTER_LIMIT_PER_HOUR)

    def test_closed_account_message(self):
        self.c_admin.post(reverse("yonetim_sube", args=[self.fis.pk]), {"action": "deactivate"})
        r = Client().post(reverse("giris"), {"username": "fisekhane", "password": PASSWORD})
        self.assertContains(r, "Bu hesap kapatılmış")


class DeployStartupTests(TestCase):
    """Render her açılışta: migrate → ornek_subeleri_kur → yonetici_hazirla. Tekrar tekrar güvenle çalışmalı."""

    def test_admin_bootstrap_is_idempotent(self):
        import os
        from unittest import mock
        with mock.patch.dict(os.environ, {"ADMIN_USERNAME": "manav", "ADMIN_PASSWORD": "Sebze-Sifresi-2026"}):
            call_command("yonetici_hazirla", stdout=StringIO())
            u = User.objects.get(username="manav")
            self.assertTrue(u.is_staff and u.check_password("Sebze-Sifresi-2026"))
            u.set_password("Panelden-Degisti-1")
            u.save()
            call_command("yonetici_hazirla", stdout=StringIO())  # yeniden başlatma şifreyi ezmemeli
            self.assertTrue(User.objects.get(username="manav").check_password("Panelden-Degisti-1"))
        with mock.patch.dict(os.environ, {"ADMIN_USERNAME": "baska", "ADMIN_PASSWORD": "123"}):
            out = StringIO()
            call_command("yonetici_hazirla", stdout=out)  # zayıf şifre: site yine açılır, yönetici açılmaz
            self.assertIn("oluşturulmadı", out.getvalue())
            self.assertFalse(User.objects.filter(username="baska").exists())

    def test_sample_list_not_restored_after_manav_removes_it(self):
        from .catalog import remove_standard
        call_command("ornek_subeleri_kur", stdout=StringIO())
        for p in list(standard_products()):
            remove_standard(p)
        call_command("ornek_subeleri_kur", stdout=StringIO())  # sunucu yeniden açıldı
        self.assertFalse(standard_products().exists())


class CsrfFriendlyTests(Base):
    def test_csrf_failure_is_turkish_and_cookies_have_own_names(self):
        from django.conf import settings
        self.assertEqual((settings.SESSION_COOKIE_NAME, settings.CSRF_COOKIE_NAME), ("manav_oturum", "manav_csrf"))
        c = Client(enforce_csrf_checks=True)
        c.get(reverse("giris"))
        c.cookies["manav_csrf"] = "baska-bir-uygulamanin-cerezi-" + "x" * 3  # başka uygulama çerezin üzerine yazmış gibi
        r = c.post(reverse("giris"), {"username": "fisekhane", "password": PASSWORD, "csrfmiddlewaretoken": "eski"})
        self.assertEqual(r.status_code, 403)
        self.assertContains(r, "Sayfanın süresi doldu", status_code=403)
        self.assertNotContains(r, "CSRF", status_code=403)


class DeleteCustomerTests(Base):
    def test_admin_deletes_customer_with_orders(self):
        self.submit(self.c_fis, {self.item(self.fis, "Patates"): "4"}, self.key(self.c_fis))
        page = self.c_admin.get(reverse("yonetim_sube", args=[self.fis.pk]))
        self.assertContains(page, "Müşteriyi sil")
        self.assertContains(page, "1 siparişi de silinecek")
        r = self.c_admin.post(reverse("yonetim_sube", args=[self.fis.pk]), {"action": "delete"})
        self.assertRedirects(r, reverse("yonetim_subeler"))
        self.assertFalse(Branch.objects.filter(name="Fişekhane").exists())
        self.assertFalse(User.objects.filter(username="fisekhane").exists())
        self.assertFalse(Order.objects.exists())
        self.assertTrue(Branch.objects.filter(name="Nişantaşı Sushico").exists())  # diğerleri yerinde
        self.assertEqual(self.c_fis.get(reverse("siparis_yeni")).status_code, 302)  # oturumu kapandı

    def test_customer_cannot_delete(self):
        r = self.c_sushi.post(reverse("yonetim_sube", args=[self.fis.pk]), {"action": "delete"})
        self.assertEqual(r.status_code, 403)
        self.assertTrue(Branch.objects.filter(pk=self.fis.pk).exists())


class ManavUXAgentTests(Base):
    """Manav (yönetim) tarafı: kullanılabilirlik, yük ve baskı/Excel düzeltmelerinin regresyon testleri."""

    STATIC = Path(__file__).resolve().parent / "static" / "siparis"

    @contextmanager
    def assertMaxQueries(self, n):
        with CaptureQueriesContext(connection) as ctx:
            yield ctx
        self.assertLessEqual(len(ctx), n, "\n".join(q["sql"][:160] for q in ctx.captured_queries))

    def _customers(self, n, names=None):
        """Ölçek için hızlı müşteri (şifre özeti hesaplanmaz; giriş gerekmez)."""
        out = []
        for i, name in enumerate(names or [f"Ölçek {i}" for i in range(n)]):
            user = User.objects.create(username=f"olcek{i}", password="!")
            b = Branch.objects.create(name=name, user=user, catalog_confirmed_at=timezone.now())
            give_standard_list(b)
            out.append(b)
        return out

    def _order(self, branch, quantities, date=None, note=""):
        data = {"idempotency_key": uuid.uuid4().hex, "delivery_date": (date or self.tomorrow).isoformat(), "note": note}
        for name, q in quantities.items():
            data[f"q_{self.item(branch, name).pk}"] = q
        res = parse_order_post(branch, data)
        self.assertTrue(res.ok, (res.errors, res.general_errors, res.date_error))
        return create_order_idempotent(branch, branch.user, res)[0]

    def _save_products(self, change=None, remove=()):
        data = {"action": "save"}
        for i, p in enumerate(standard_products(), start=1):
            data.update({f"pos_{p.pk}": str(i), f"name_{p.pk}": p.name, f"unit_{p.pk}": p.unit})
            if p.pk in remove:
                data[f"remove_{p.pk}"] = "on"
        if change:
            change(data)
        return self.c_admin.post(reverse("yonetim_urunler"), data)

    def _shared_names(self, branch):
        return [i.display_name for i in branch.active_items() if i.product.in_standard_list]

    # --- Yük: ortak ürün listesi müşteri sayısıyla büyümemeli -----------------------------

    def test_product_list_save_cost_does_not_grow_with_customers(self):
        def move_last_to_top(data):  # tek ürünü başa almak 50 ürünün sırasını değiştirir
            data[f"pos_{list(standard_products())[-1].pk}"] = "0"

        with CaptureQueriesContext(connection) as few:
            self._save_products(move_last_to_top)
        self._customers(12)
        with CaptureQueriesContext(connection) as many:
            self._save_products(move_last_to_top)
        # Önceden ürün x müşteri başına 2 sorgu vardı (35 müşteride ~3.700 sorgu, ~1,5 sn).
        self.assertEqual(len(few), len(many))
        self.assertLess(len(many), 80)
        names = [p.name for p in standard_products()]
        self.assertEqual(names[:2], ["Mantar", "Çin turpu"])  # iki kez "sondakini başa al"
        for b in Branch.objects.all():
            self.assertEqual(self._shared_names(b), names, b.name)

    def test_remove_all_then_add_reaches_every_customer_with_few_queries(self):
        self._customers(8)
        with self.assertMaxQueries(70):
            r = self._save_products(remove={p.pk for p in standard_products()})
        self.assertRedirects(r, reverse("yonetim_urunler"))
        self.assertFalse(standard_products().exists())
        for b in Branch.objects.all():
            self.assertEqual(self._shared_names(b), [], b.name)
        self.assertEqual([i.display_name for i in self.fis.active_items()], ["Salata"])  # müşteriye özel kalır
        lines = "\n".join(f"Ürün {i}" for i in range(30)) + "\nMaydanoz ; bağ"
        with self.assertMaxQueries(50):
            self.c_admin.post(reverse("yonetim_urunler"), {"action": "add", "lines": lines, "unit": "kg"})
        expected = [f"Ürün {i}" for i in range(30)] + ["Maydanoz"]
        for b in Branch.objects.all():
            self.assertEqual(self._shared_names(b), expected, b.name)
        self.assertEqual(self.item(self.sushi, "Maydanoz").unit, "bag")

    def test_shared_change_updates_standard_row_but_not_custom_row_of_same_product(self):
        muz = self.item(self.fis, "Muz")
        ozel = add_item(self.fis, "MUZ (adet)", "adet", product=muz.product)  # aynı ürüne bağlı özel satır
        self._save_products(lambda d: d.update({f"name_{muz.product_id}": "Muz (yerli)"}))
        muz.refresh_from_db()
        ozel.refresh_from_db()
        self.assertEqual(muz.display_name, "Muz (yerli)")
        self.assertEqual(self.sushi.items.get(product=muz.product).display_name, "Muz (yerli)")
        self.assertEqual((ozel.display_name, ozel.unit, ozel.is_active), ("MUZ (adet)", "adet", True))
        self._save_products(remove={muz.product_id})
        muz.refresh_from_db()
        ozel.refresh_from_db()
        self.assertFalse(muz.is_active)
        self.assertTrue(ozel.is_active)
        self.assertFalse(self.sushi.items.get(product=muz.product).is_active)

    # --- Yük: siparişler ekranı ve yoklama sipariş sayısıyla büyümemeli ---------------------

    def test_dashboard_and_polling_query_counts_do_not_grow_with_orders(self):
        def counts():
            first = Order.objects.exclude(status="teslim").order_by("created_at", "id").first()
            out = []
            for url in (reverse("yonetim_panel"), reverse("yonetim_panel") + "?liste=teslim",
                        reverse("yonetim_satirlar") + f"?siparis={first.pk}",
                        reverse("yonetim_satirlar") + "?liste=teslim&bos=1",
                        reverse("yonetim_siparis", args=[first.pk])):
                with CaptureQueriesContext(connection) as ctx:
                    self.assertEqual(self.c_admin.get(url).status_code, 200)
                out.append(len(ctx))
            return out

        def add_orders(n):
            for i in range(n):
                o = self._order(self.fis if i % 2 else self.sushi, {"Patates": "2", "Limon": "1", "Muz": "0,5"})
                if i % 3 == 0:
                    Order.objects.filter(pk=o.pk).update(status="teslim", status_changed_at=timezone.now())

        add_orders(4)
        small = counts()
        add_orders(20)
        self.assertEqual(small, counts())
        self.assertLessEqual(counts()[2], 6)  # yoklama: oturum, kullanıcı, sıra, ürün sayıları, sayaçlar, aynı gün
        rows = self.c_admin.get(reverse("yonetim_satirlar")).content.decode()
        self.assertIn("· 3 ürün ·", rows)  # ürün sayısı ayrı sorguyla doğru hesaplanıyor
        delivered = self.c_admin.get(reverse("yonetim_satirlar") + "?liste=teslim&bos=1").content.decode()
        self.assertEqual(delivered.count("· 3 ürün ·"), Order.objects.filter(status="teslim").count())

    # --- Siparişler ekranı: akış ve metinler ---------------------------------------------

    def test_delivered_keeps_filter_and_opens_next_in_that_filter(self):
        today = self._order(self.sushi, {"Patates": "1"}, date=timezone.localdate())
        a = self._order(self.fis, {"Patates": "1"})
        b = self._order(self.sushi, {"Limon": "2"})
        tarih = self.tomorrow.isoformat()
        nxt = reverse("yonetim_siparis", args=[a.pk]) + f"?tarih={tarih}&sube="
        r = self.c_admin.post(reverse("yonetim_siparis_durum", args=[a.pk]), {"status": "teslim", "next": nxt})
        self.assertEqual(r["Location"], reverse("yonetim_panel") + f"?tarih={tarih}")
        page = self.c_admin.get(r["Location"]).content.decode()
        self.assertIn(f'data-secili="{b.pk}"', page)  # süzgeçteki sıradaki açıldı (bugünkü değil)
        self.assertNotIn(f'data-id="{today.pk}"', page)
        self.assertIn("Yanlışlıkla bastıysanız", page)
        # Başka siteye yönlendiren "next" yok sayılır.
        r = self.c_admin.post(reverse("yonetim_siparis_durum", args=[b.pk]),
                              {"status": "teslim", "next": f"https://kotu.example/?tarih={tarih}"})
        self.assertEqual(r["Location"], reverse("yonetim_panel"))

    def test_empty_state_texts_match_tab_and_filter(self):
        self._order(self.fis, {"Patates": "1"})  # bekleyen bir sipariş var
        page = self.c_admin.get(reverse("yonetim_panel") + "?liste=teslim").content.decode()
        self.assertIn("Henüz teslim edilen sipariş yok", page)
        self.assertNotIn("Şu an bekleyen sipariş yok", page)
        page = self.c_admin.get(reverse("yonetim_panel") + "?durum=hazir").content.decode()
        self.assertIn("Filtreye uyan sipariş yok", page)
        self.assertNotIn("Şu an bekleyen sipariş yok", page)
        Order.objects.all().delete()
        self.assertContains(self.c_admin.get(reverse("yonetim_panel")), "Şu an bekleyen sipariş yok")

    def test_status_buttons_above_slip_with_meanings_and_sound_fallback(self):
        o = self._order(self.fis, {"Patates": "4"})
        html = self.c_admin.get(reverse("yonetim_siparis", args=[o.pk])).content.decode()
        self.assertLess(html.index('class="durum no-print"'), html.index('<article class="fis"'))
        self.assertIn("Hazır: toplandı, yola çıkacak", html)
        self.assertIn('id="ses-ac"', html)
        js = (self.STATIC / "dashboard.js").read_text()
        # Ses bağlamı sayfa açılırken kurulur (siparişe/"Teslim edildi"ye tıklayınca gelinen sayfada
        # yeniden tıklamadan ses çalsın); başlıktaki sayı ilk yoklamayı beklemez.
        self.assertRegex(js, r"\n  unlockAudio\(\);\n")
        self.assertIn("setTitle(lastNew);", js)
        self.assertIn("n > lastNew", js)
        self.assertIn(".ses-ac[hidden] { display: none; }", (self.STATIC / "app.css").read_text())

    # --- Müşteriler -------------------------------------------------------------------

    def test_customer_list_sorted_turkish_and_cheap(self):
        self._customers(0, names=["Zeyrek", "Çiya", "Cihangir", "Şişli", "Sarıyer", "İstinye", "Ihlamur"])
        with self.assertMaxQueries(5):
            html = self.c_admin.get(reverse("yonetim_subeler")).content.decode()
        names = re.findall(r'<a href="/yonetim/subeler/\d+/"><strong>(.*?)</strong>', html)
        self.assertEqual(names, ["Cihangir", "Çiya", "Fişekhane", "Ihlamur", "İstinye", "Nişantaşı Sushico",
                                 "Sarıyer", "Şişli", "Zeyrek"])
        panel = self.c_admin.get(reverse("yonetim_panel")).content.decode()
        options = re.findall(r'<option value="\d+" >(.*?)</option>', panel)
        self.assertEqual(len(options), 9)
        self.assertEqual(options, sorted(options, key=tr_sort_key))

    def test_customer_catalog_page_does_not_repeat_every_customer_name(self):
        self._customers(5)
        with self.assertMaxQueries(10):
            html = self.c_admin.get(reverse("yonetim_katalog", args=[self.sushi.pk])).content.decode()
        self.assertIn("Muz — ortak liste", html)
        self.assertNotIn("Muz — Fişekhane", html)  # önceden her seçenekte tüm müşteriler: 35 müşteride 2 MB
        self.assertIn("Salata — Fişekhane", html)  # müşteriye özel ürünün kimde olduğu yine görünür

    def test_customer_catalog_save_without_changes_is_cheap(self):
        data = {"action": "save"}
        for i, it in enumerate(self.fis.active_items(), start=1):
            data.update({f"pos_{it.pk}": str(i), f"name_{it.pk}": it.display_name, f"unit_{it.pk}": it.unit,
                         f"confirm_{it.pk}": "on", f"product_{it.pk}": str(it.product_id)})
        self.c_admin.post(reverse("yonetim_katalog", args=[self.fis.pk]), data)  # sıra numaraları 1..N olur
        with self.assertMaxQueries(10):  # önceden satır başına 2 sorgu (~100)
            r = self.c_admin.post(reverse("yonetim_katalog", args=[self.fis.pk]), data)
        self.assertEqual(r.status_code, 302)

    def test_password_change_message_repeats_credentials(self):
        r = self.c_admin.post(reverse("yonetim_sube", args=[self.fis.pk]),
                              {"action": "password", "password": "Yeni-Sifre-77"}, follow=True)
        self.assertContains(r, "Kullanıcı adı: fisekhane · Şifre: Yeni-Sifre-77")
        self.assertTrue(Client().login(username="fisekhane", password="Yeni-Sifre-77"))

    def test_destructive_actions_ask_first(self):
        html = self.c_admin.get(reverse("yonetim_urunler")).content.decode()
        self.assertIn('<form method="post" id="liste-formu">', html)
        self.assertIn("2 müşterinin sipariş ekranından kalkacak", html)
        html = self.c_admin.get(reverse("yonetim_sube", args=[self.fis.pk])).content.decode()
        self.assertRegex(html, r'value="deactivate" type="submit"\s+onclick="return confirm\(')

    def test_add_error_keeps_typed_lines(self):
        r = self.c_admin.post(reverse("yonetim_urunler"), {"action": "add", "lines": "Pancar\nLitre süt ; litre", "unit": "adet"})
        self.assertContains(r, "tanınmayan birim")
        self.assertContains(r, "Pancar\nLitre süt ; litre</textarea>")
        self.assertContains(r, '<option value="adet" selected>')
        self.assertFalse(standard_products().filter(name="Pancar").exists())
        r = self.c_admin.post(reverse("yonetim_katalog", args=[self.fis.pk]),
                              {"action": "add", "bulk": "Pancar\nX ; litre", "default_unit": "bag"})
        self.assertContains(r, "Pancar\nX ; litre</textarea>")
        self.assertContains(r, '<option value="bag" selected>')

    # --- Fiş, satın alma listesi, Excel -------------------------------------------------

    def test_long_words_wrap_inside_80mm_slip(self):
        css = (self.STATIC / "app.css").read_text()
        self.assertRegex(css, r"\.fis-tablo th, \.fis-tablo td \{[^}]*overflow-wrap: anywhere;")

    def test_purchase_list_is_wide_and_parts_flow_inline(self):
        self._order(self.fis, {"Patates": "4"})
        self._order(self.sushi, {"Patates": "3"})
        html = self.c_admin.get(reverse("yonetim_satin_alma") + f"?tarih={self.tomorrow.isoformat()}").content.decode()
        self.assertIn('<main class="wrap wide">', html)
        self.assertIn("<span>Fişekhane: 4 kg</span> · <span>Nişantaşı Sushico: 3 kg</span>", html)

    def test_excel_slip_rows_grow_for_long_names_and_notes(self):
        from .excel import _line_count
        self.assertEqual(_line_count("Muz", 20), 1)
        self.assertEqual(_line_count("Birinci\nİkinci\nÜçüncü", 44), 3)
        self.assertEqual(_line_count("X" * 45, 20), 3)
        long_name = "Kırmızı kapya biber (közlemelik, iri boy, Antalya serası)"
        self.assertEqual(_line_count(long_name, 20), 3)
        add_standard([(long_name, "kg")])
        Branch.objects.filter(pk=self.fis.pk).update(name="Kadıköy Çiya Sofrası ve Kebapçısı Şubesi")
        self.fis.refresh_from_db()
        o = self._order(self.fis, {long_name: "2,5", "Patates": "4"},
                        note="Birinci satır\nİkinci satır\nÜçüncü satır\nDördüncü satır")
        for url in (reverse("yonetim_siparis_excel", args=[o.pk]),
                    reverse("yonetim_fisler_excel") + f"?tarih={self.tomorrow.isoformat()}"):
            ws = load_workbook(BytesIO(self.c_admin.get(url).content)).active
            height = {ws.cell(row=r, column=1).value: ws.row_dimensions[r].height for r in range(1, ws.max_row + 1)}
            self.assertTrue(ws["A1"].alignment.wrap_text)
            self.assertGreaterEqual(height["KADIKÖY ÇİYA SOFRASI VE KEBAPÇISI ŞUBESİ"], 38)  # 2 satır, kesilmez
            self.assertGreaterEqual(height[long_name], 48)  # 3 satır
            self.assertEqual(height["Patates"], 20)  # kısa ad: eskisi gibi
            note = next(k for k in height if str(k).startswith("Not:"))
            self.assertGreaterEqual(height[note], 4 * 15)  # alt alta 4 satır
            self.assertEqual(ws.cell(row=3, column=2).data_type, "n")  # miktar hâlâ sayı


class SecurityAgentTests(Base):
    """Güvenlik denetiminde bulunan sorunların gerileme testleri."""

    def setUp(self):
        super().setUp()
        from django.core.cache import cache
        cache.clear()

    # --- Giriş kilidi ----------------------------------------------------------

    def test_lockout_cannot_be_bypassed_with_unicode_lookalike_usernames(self):
        c = Client()
        for _ in range(5):
            c.post(reverse("giris"), {"username": "fisekhane", "password": "yanlis-sifre"})
        # Giriş formu adı kırpıp NFKC ile sadeleştirir: bu yazımların hepsi "fisekhane" hesabına
        # girer, o yüzden hepsi aynı kilide takılmalı (önceden her biri ayrı sayaç alıyordu).
        for variant in ("ｆｉｓｅｋｈａｎｅ", "𝐟𝐢sekhane", " fisekhane "):
            r = c.post(reverse("giris"), {"username": variant, "password": PASSWORD})
            self.assertEqual(r.status_code, 429, variant)
        self.assertNotIn("_auth_user_id", c.session)

    def test_lockout_window_starts_at_first_failure(self):
        from types import SimpleNamespace
        from unittest import mock

        start = timezone.now().timestamp()
        now = [start]
        with mock.patch("siparis.views.time", SimpleNamespace(time=lambda: now[0])):
            c = Client()
            for minute in (0, 1, 2, 3, 10):  # sonraki hatalar pencereyi uzatmaz
                now[0] = start + minute * 60
                c.post(reverse("giris"), {"username": "fisekhane", "password": "yanlis-sifre"})
            now[0] = start + 11 * 60
            self.assertEqual(c.post(reverse("giris"), {"username": "fisekhane", "password": PASSWORD}).status_code, 429)
            now[0] = start + 16 * 60
            self.assertEqual(c.post(reverse("giris"), {"username": "fisekhane", "password": PASSWORD}).status_code, 302)

    def test_lockout_lasts_15_minutes_with_database_cache(self):
        from datetime import timezone as dt_timezone

        from django.db import connection
        from django.test import override_settings

        db_cache = {"default": {"BACKEND": "django.core.cache.backends.db.DatabaseCache", "LOCATION": "guvenlik_test_onbellek"}}
        with override_settings(CACHES=db_cache):
            call_command("createcachetable", verbosity=0)
            c = Client()
            for _ in range(5):
                c.post(reverse("giris"), {"username": "fisekhane", "password": "yanlis-sifre"})
            self.assertEqual(c.post(reverse("giris"), {"username": "fisekhane", "password": PASSWORD}).status_code, 429)
            with connection.cursor() as cur:
                cur.execute("SELECT expires FROM guvenlik_test_onbellek")
                expires = [e if timezone.is_aware(e) else e.replace(tzinfo=dt_timezone.utc) for (e,) in cur.fetchall()]
        # Bu önbellekte cache.incr() süreyi 5 dakikaya çekiyordu; kilit 15 dakika sürmeli.
        self.assertEqual(len(expires), 1)
        self.assertGreater(expires[0], timezone.now() + timedelta(minutes=14))

    def test_django_admin_login_form_is_not_a_lockout_bypass(self):
        anon = Client()
        r = anon.post("/django-yonetim/login/?next=/django-yonetim/", {"username": "manav", "password": PASSWORD})
        self.assertEqual(r.status_code, 302)
        self.assertTrue(r["Location"].startswith(reverse("giris") + "?next="))
        self.assertNotIn("_auth_user_id", anon.session)  # şifre hiç denenmedi
        r = anon.get("/django-yonetim/", follow=True)
        self.assertEqual(r.request["PATH_INFO"], reverse("giris"))
        # Müşteri hesabı yönlendirme döngüsüne girmez, "Erişim yok" görür.
        self.assertEqual(self.c_fis.get("/django-yonetim/", follow=True).status_code, 403)
        # Manav kilitli /giris/ formundan girip teknik panele geçer.
        c = Client()
        r = c.post(reverse("giris"), {"username": "manav", "password": PASSWORD, "next": "/django-yonetim/"}, follow=True)
        self.assertEqual((r.status_code, r.request["PATH_INFO"]), (200, "/django-yonetim/"))

    def test_null_bytes_never_reach_the_database(self):
        # PostgreSQL NUL içeren metni reddeder: giriş ve kayıt formu herkese açık 500 hatası veriyordu.
        r = Client().post(reverse("giris"), {"username": "fis\x00ekhane", "password": "yanlis-sifre"})
        self.assertEqual(r.status_code, 200)
        r = Client().post(reverse("kayit"), {"name": "Boş\x00luk", "phone": "0532 123 45 67", "username": "bosluk", "password": "Lahana-2026"})
        self.assertContains(r, "Kaydınız alındı")
        self.assertEqual(Branch.objects.get(user__username="bosluk").name, "Boşluk")

    # --- Excel ---------------------------------------------------------------

    def test_excel_exports_survive_control_characters(self):
        self.submit(self.c_fis, {self.item(self.fis, "Patates"): "4"}, self.key(self.c_fis), note="Kapı\x01 zili\x07 bozuk\x00")
        order = Order.objects.get()
        self.assertEqual(order.note, "Kapı zili bozuk")  # kontrol karakterleri kaydedilmez
        # Eski kayıtlarda (ya da teknik panelden yazılmış) kontrol karakteri olsa da dosyalar oluşmalı.
        Order.objects.filter(pk=order.pk).update(note="Eski\x02 not", branch_name="Fişek\x1bhane")
        order.lines.update(product_name="Pata\x0btes")
        d = self.tomorrow.isoformat()
        expected = {
            f"/yonetim/siparis/{order.pk}/excel/": {"FİŞEKHANE", "Patates", "Not: Eski not"},
            f"/yonetim/fisler/excel/?tarih={d}": {"FİŞEKHANE", "Patates", "Not: Eski not"},
            f"/yonetim/satin-alma/excel/?tarih={d}": {"Fişekhane: 4 kg"},
        }
        for url, texts in expected.items():
            r = self.c_admin.get(url)
            self.assertEqual(r.status_code, 200, url)
            values = {c.value for row in load_workbook(BytesIO(r.content)).active.iter_rows() for c in row}
            self.assertTrue(texts <= values, (url, texts - values))

    # --- Benzer restoran adları ------------------------------------------------

    def test_lookalike_restaurant_names_are_rejected(self):
        # Fişte ad büyük harfle basılır: "FİŞEKHANE" ile "Fişekhane" kâğıtta ayırt edilemez.
        for i, name in enumerate(["FİŞEKHANE", "fisekhane", "Fişekhane​", "Fişek-hane", "NİŞANTAŞI SUSHİCO"]):
            r = Client().post(reverse("kayit"), {"name": name, "phone": "0532 123 45 67", "username": f"sahte{i}", "password": "Lahana-2026"})
            self.assertContains(r, "Bu adla kayıtlı bir restoran var", status_code=400, msg_prefix=repr(name))
        self.assertEqual(Branch.objects.count(), 2)
        # Görünmeyen karakterler (sıfır genişlikli boşluk, yön çeviren işaret) ve kontrol karakterleri atılır.
        r = Client().post(reverse("kayit"), {"name": "Yeni​‮ Lokanta\x01", "phone": "0532 123 45 67", "username": "yeni", "password": "Lahana-2026"})
        self.assertContains(r, "Kaydınız alındı")
        self.assertEqual(Branch.objects.get(user__username="yeni").name, "Yeni Lokanta")
        # Yönetici de başka bir müşteriye benzeyen ad veremez; kendi adının yazımını değiştirebilir.
        url = reverse("yonetim_sube", args=[self.sushi.pk])
        self.assertContains(self.c_admin.post(url, {"action": "rename", "name": "FİŞEKHANE"}), "Bu adla bir müşteri zaten var.")
        self.assertEqual(self.c_admin.post(url, {"action": "rename", "name": "NİŞANTAŞI  SUSHİCO\x00"}).status_code, 302)
        self.sushi.refresh_from_db()
        self.assertEqual(self.sushi.name, "NİŞANTAŞI SUSHİCO")

    # --- Beklenmedik kimlikler -------------------------------------------------

    def test_odd_ids_do_not_cause_server_errors(self):
        # "²" str.isdigit() için rakamdır ama int() çeviremez; çok uzun sayılar da int()'te hata verir.
        patates = self.item(self.fis, "Patates")
        key = self.key(self.c_fis)
        for extra in ({"q_²": "5"}, {"repeated_from": "²"}, {"repeated_from": "9" * 5000}):
            self.assertEqual(self.submit(self.c_fis, {patates: "1"}, key, step="review", **extra).status_code, 200, extra)
        for url in ("/yonetim/?siparis=²", "/yonetim/?sube=²", "/yonetim/siparis-satirlari/?siparis=" + "9" * 5000):
            self.assertEqual(self.c_admin.get(url).status_code, 200, url[:40])
        self.assertEqual(self.c_admin.post(reverse("yonetim_subeler"), {"action": "approve", "branch": "abc"}).status_code, 404)
        r = self.c_admin.post(reverse("yonetim_katalog", args=[self.fis.pk]), {"action": "restore", "item": "²"})
        self.assertEqual(r.status_code, 404)

    # --- CSRF (koruma yerinde; gerilemeye karşı) --------------------------------

    def test_csrf_is_enforced_on_every_state_changing_endpoint(self):
        from .models import Product

        patates = self.item(self.fis, "Patates")
        self.submit(self.c_fis, {patates: "4"}, self.key(self.c_fis))
        order = Order.objects.get()
        new_order = {"idempotency_key": "b" * 32, "delivery_date": self.tomorrow.isoformat(), "step": "submit", f"q_{patates.pk}": "1"}
        posts = [
            (None, reverse("giris"), {"username": "fisekhane", "password": PASSWORD}),
            (None, reverse("kayit"), {"name": "Yeni", "phone": "05321234567", "username": "yeni", "password": "Lahana-2026"}),
            (self.fis.user, reverse("cikis"), {}),
            (self.fis.user, reverse("siparis_yeni"), new_order),
            (self.admin, reverse("yonetim_siparis_durum", args=[order.pk]), {"status": "teslim"}),
            (self.admin, reverse("yonetim_subeler"), {"name": "Yeni", "username": "yeni", "password": PASSWORD}),
            (self.admin, reverse("yonetim_sube", args=[self.sushi.pk]), {"action": "delete"}),
            (self.admin, reverse("yonetim_katalog", args=[self.sushi.pk]), {"action": "add", "bulk": "Zehir"}),
            (self.admin, reverse("yonetim_urunler"), {"action": "add", "lines": "Zehir"}),
        ]
        for user, url, data in posts:
            c = Client(enforce_csrf_checks=True)
            if user:
                c.force_login(user)
            self.assertEqual(c.post(url, data).status_code, 403, url)
        order.refresh_from_db()
        self.assertEqual((order.status, Order.objects.count()), ("yeni", 1))
        self.assertTrue(Branch.objects.filter(pk=self.sushi.pk).exists())
        self.assertFalse(Branch.objects.filter(name="Yeni").exists())
        self.assertFalse(Product.objects.filter(name="Zehir").exists())

    # --- Üretim ayarları ve hata sayfaları ----------------------------------------

    def test_production_settings_pass_deploy_check(self):
        import os
        import secrets
        import subprocess
        import sys
        import tempfile
        from pathlib import Path

        from django.conf import settings

        env = {k: v for k, v in os.environ.items() if not k.startswith(("DJANGO_", "DATABASE_URL", "RENDER"))}
        env.update(
            DATABASE_URL=f"sqlite:///{Path(tempfile.gettempdir()) / 'manav-deploy-check.sqlite3'}",
            DJANGO_SECRET_KEY=secrets.token_urlsafe(50), DJANGO_ALLOWED_HOSTS="example.com",
        )
        run = lambda *args: subprocess.run([sys.executable, *args], cwd=settings.BASE_DIR, env=env, capture_output=True, text=True)
        r = run("manage.py", "check", "--deploy", "--fail-level", "WARNING")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        r = run("-c", "import os, django; os.environ['DJANGO_SETTINGS_MODULE'] = 'manav.settings'; django.setup(); "
                      "from django.conf import settings as s; print(s.DEBUG, s.SECURE_HSTS_SECONDS, s.CACHES['default']['BACKEND'])")
        self.assertEqual(r.stdout.split(), ["False", "31536000", "django.core.cache.backends.db.DatabaseCache"], r.stderr)
        # Ortak sayaç tablosu sunucu her açıldığında, gunicorn başlamadan kurulmalı.
        start = (Path(settings.BASE_DIR) / "render.yaml").read_text()
        self.assertLess(start.index("createcachetable"), start.index("gunicorn"))

    def test_error_pages_are_turkish(self):
        from django.core.exceptions import SuspiciousOperation
        from django.test import RequestFactory
        from django.views import defaults

        req = RequestFactory().get("/")
        r = defaults.server_error(req)
        self.assertEqual(r.status_code, 500)
        self.assertIn("Bir sorun oluştu", r.content.decode())
        r = defaults.bad_request(req, SuspiciousOperation())
        self.assertEqual(r.status_code, 400)
        self.assertIn("İstek anlaşılamadı", r.content.decode())


class MessageStorageTests(Base):
    def test_password_message_never_travels_in_a_cookie(self):
        r = self.c_admin.post(reverse("yonetim_subeler"), {"name": "Galata", "username": "galata", "password": "Mezeler-2026x"})
        self.assertEqual(r.status_code, 302)
        for c in r.cookies.values():
            self.assertNotIn("Mezeler-2026x", c.value)
        self.assertNotIn("messages", r.cookies)
        page = self.c_admin.get(r["Location"]).content.decode()
        self.assertIn("Mezeler-2026x", page)  # manav ekranda bir kez görür
        self.assertNotIn("Mezeler-2026x", self.c_admin.get(reverse("yonetim_subeler")).content.decode())  # sonra kaybolur


class RestaurantUXAgentTests(Base):
    """Restoran ekranlarının telefonda (320–412 px) denenmesinde bulunan sorunların regresyon testleri."""

    def setUp(self):
        super().setUp()
        from django.core.cache import cache
        cache.clear()

    def static(self, name):
        from pathlib import Path
        return (Path(__file__).resolve().parent / "static" / "siparis" / name).read_text()

    def test_product_search_really_hides_rows_and_ignores_turkish_letters(self):
        # .prow { display: grid } "hidden" özniteliğini eziyordu: arama ekranda hiçbir satırı gizlemiyordu.
        self.assertIn("[hidden] { display: none !important; }", self.static("app.css"))
        js = self.static("order.js")
        self.assertIn('normalize("NFD")', js)  # "sogan" → Soğan, "cilek" → Çilek
        self.assertIn('.replace(/ı/g, "i")', js)

    def test_enter_in_search_box_does_not_submit_the_order(self):
        # Klavyedeki "Ara/Git" formu gönderiyordu (tarih hatasına ya da kontrol ekranına atlıyordu).
        js = self.static("order.js")
        handler = js[js.index('search.addEventListener("keydown"'):][:300]
        self.assertIn("e.preventDefault()", handler)
        self.assertIn("visibleInputs()[0]", handler)  # bulunan ilk ürünün miktar kutusuna geçer

    def test_login_accepts_username_as_typed_at_signup(self):
        # Kayıtta "Fişekhane" yazan, kullanıcı adı "fisekhane" olduğu için giriş yapamıyordu.
        for typed in ("Fişekhane", "FİŞEKHANE ", "fisekhane"):
            c = Client()
            self.assertEqual(c.post(reverse("giris"), {"username": typed, "password": PASSWORD}).status_code, 302, typed)
            self.assertEqual(int(c.session["_auth_user_id"]), self.fis.user.pk)
        self.assertEqual(Client().post(reverse("giris"), {"username": "manav", "password": PASSWORD}).status_code, 302)
        # Farklı yazılışlar aynı hesabın hatalı denemesi sayılır: kilit atlatılamaz.
        c = Client()
        for _ in range(5):
            c.post(reverse("giris"), {"username": "Fişekhane", "password": "yanlis-sifre"})
        self.assertEqual(c.post(reverse("giris"), {"username": "fisekhane", "password": PASSWORD}).status_code, 429)

    def test_pending_signup_typed_as_at_signup_gets_friendly_notice(self):
        Client().post(reverse("kayit"), {"name": "Karaköy Lokantası", "phone": "0532 123 45 67",
                                         "username": "Karaköy", "password": "Lahana-2026"})
        r = Client().post(reverse("giris"), {"username": "Karaköy", "password": "Lahana-2026"})
        self.assertContains(r, "manav onayı bekleniyor")
        self.assertContains(r, '<div class="alert alert-info" role="status">')  # hata değil, bekleme bilgisi
        self.assertNotContains(r, "alert-error")

    def test_wrong_password_message_is_plain_turkish(self):
        r = Client().post(reverse("giris"), {"username": "fisekhane", "password": "yanlis-sifre"})
        self.assertContains(r, "Kullanıcı adı ya da şifre yanlış.")
        self.assertNotContains(r, "parola")
        page = Client().get(reverse("giris")).content.decode()
        self.assertIn('spellcheck="false"', page)
        self.assertIn('id="sifre-goster"', page)  # yanlış yazılan şifre görülebilsin

    def test_signup_password_messages_say_sifre(self):
        data = {"name": "Karaköy Lokantası", "phone": "0532 123 45 67", "username": "karakoy"}
        self.assertContains(Client().post(reverse("kayit"), {**data, "password": "kisa"}), "Şifre çok kısa", status_code=400)
        r = Client().post(reverse("kayit"), {**data, "password": "12345678"})
        self.assertContains(r, "yalnızca rakamlardan", status_code=400)
        self.assertNotContains(r, "parola", status_code=400)

    def test_session_expired_while_ordering_explains_on_login_page(self):
        patates = self.item(self.fis, "Patates")
        r = Client().post(reverse("siparis_yeni"), {"idempotency_key": "a" * 32, "delivery_date": self.tomorrow.isoformat(),
                                                    "step": "review", f"q_{patates.pk}": "2"}, follow=True)
        self.assertEqual(r.redirect_chain[-1][0], reverse("giris") + "?next=/siparis/")
        self.assertContains(r, "Oturumunuz kapanmış")
        self.assertNotContains(Client().get(reverse("siparis_yeni"), follow=True), "Oturumunuz kapanmış")
        self.assertFalse(Order.objects.exists())

    def test_send_after_session_loss_goes_to_login_instead_of_endless_retry(self):
        # fetch girişe yönlenince HTML geliyordu; "Bağlantı sorunu / Tekrar dene" sonsuza dek tekrarlanıyordu.
        js = self.static("order.js")
        self.assertIn("r.redirected", js)
        self.assertIn("plainSubmit(); return null;", js)
        self.assertIn("AbortController", js)  # asılı kalan istek de "Tekrar dene"ye düşer

    def test_back_button_after_sending_does_not_offer_to_send_again(self):
        key = self.key(self.c_fis)
        r = self.submit(self.c_fis, {self.item(self.fis, "Patates"): "4"}, key)
        order = Order.objects.get()
        self.assertContains(self.c_fis.get(r["Location"]), f'data-sent-key="{key}"')
        self.assertNotContains(self.c_fis.get(reverse("siparis_detay", args=[order.pk])), "data-sent-key")
        js = self.static("order.js")
        self.assertIn('addEventListener("pageshow"', js)
        self.assertIn("window.location.replace(data.redirect)", js)
        self.assertIn("if (alreadySent(rBranch, rKey)) { window.location.replace(review.action); return; }", js)

    def test_returning_to_confirmation_keeps_new_unsent_draft(self):
        # Onay ekranı her açılışta taslağı siliyordu: "Yeni sipariş"te yarım bırakılan liste, geri tuşuyla
        # önceki onay ekranına dönünce kayboluyordu. Artık yalnızca o siparişin kendi taslağı silinir.
        js = self.static("order.js")
        self.assertIn("draft.key === cKey", js)
        self.assertNotIn("ls.removeItem(draftKey(conf.dataset.clearDraft))", js)

    def test_retry_confirmation_reassures(self):
        key = self.key(self.c_fis)
        q = {self.item(self.fis, "Patates"): "4"}
        self.submit(self.c_fis, q, key)
        r = self.c_fis.get(self.submit(self.c_fis, q, key)["Location"])
        self.assertContains(r, "<h1>Siparişiniz alındı</h1>")
        self.assertContains(r, "ikinci bir sipariş oluşturmadı")
        self.assertEqual(Order.objects.count(), 1)

    def test_confirmation_lines_fit_phone_and_dark_mode(self):
        # Yazıcı fişi tablosu 320 px'te yatay kaydırma yapıyor, karanlık modda başlık satırı okunmuyordu.
        self.submit(self.c_fis, {self.item(self.fis, "Patates"): "2,5"}, self.key(self.c_fis))
        html = self.c_fis.get(reverse("siparis_detay", args=[Order.objects.get().pk])).content.decode()
        self.assertIn('class="summary-table"', html)
        self.assertNotIn("slip-table", html)
        self.assertIn("<strong>2,5</strong> kg", html)

    def test_big_kg_hint_suggests_an_enterable_value(self):
        from .services import big_quantity_warnings
        muz = self.item(self.fis, "Muz")
        self.assertIn("0,064 yazın", big_quantity_warnings([(muz, Decimal("64.1"))])[muz.pk])  # 0,0641 değil
        self.assertIn("0,5 yazın", big_quantity_warnings([(muz, Decimal("500"))])[muz.pk])
        self.assertIn("Math.round(val) / 1000", self.static("order.js"))  # 0,06409999… değil

    def test_old_draft_does_not_bring_back_a_past_delivery_date(self):
        self.assertIn("saved.date >= dateInput.min", self.static("order.js"))
        html = self.c_fis.get(reverse("siparis_yeni")).content.decode()
        self.assertIn(f'min="{timezone.localdate().isoformat()}"', html)

    def test_repeat_page_does_not_overwrite_unsent_draft(self):
        self.submit(self.c_fis, {self.item(self.fis, "Patates"): "4"}, self.key(self.c_fis))
        self.assertContains(self.c_fis.get(reverse("siparis_tekrarla")), 'data-repeat="1"')
        self.assertNotContains(self.c_fis.get(reverse("siparis_yeni")), "data-repeat")
        self.assertIn('form.dataset.repeat !== "1"', self.static("order.js"))

    def test_small_screen_tap_targets_and_password_row(self):
        css = self.static("app.css")
        self.assertRegex(css, r"\.other-date summary \{[^}]*min-height: 44px")
        self.assertIn(".order-head .btn-sm { min-height: 44px; }", css)
        self.assertIn(".field > .pw-row", css)  # "Göster" şifre kutusunun altına düşüyordu
        self.assertIn(".login .center a { display: inline-flex; align-items: center; min-height: 44px; }", css)
        self.assertIn("scroll-padding-bottom", css)  # Enter ile geçilen kutu alttaki çubuğun arkasında kalmasın

    def test_order_form_accessibility(self):
        html = self.c_fis.get(reverse("siparis_yeni")).content.decode()
        patates = self.item(self.fis, "Patates")
        self.assertEqual(html.count('aria-pressed="false"'), 3)  # seçili gün ekran okuyucuya bildirilir
        self.assertIn(f'aria-describedby="u_{patates.pk} err_{patates.pk}"', html)  # birim (kg) de okunur
        self.assertIn(f'<span class="unit" id="u_{patates.pk}"', html)
        self.assertIn('id="date-err" role="alert"', html)
        self.assertIn('setAttribute("aria-pressed"', self.static("order.js"))

    def test_server_error_page_is_turkish(self):
        from django.test import RequestFactory
        from django.views.defaults import server_error
        r = server_error(RequestFactory().get("/siparis/"))
        self.assertEqual(r.status_code, 500)
        self.assertIn("Bir sorun oluştu", r.content.decode())
        self.assertNotIn("Server Error", r.content.decode())


class CacheTableMigrationTests(TestCase):
    def test_migrate_creates_the_cache_table_when_cache_is_in_the_database(self):
        from django.db import connection
        from django.test import override_settings
        cache_conf = {"default": {"BACKEND": "django.core.cache.backends.db.DatabaseCache", "LOCATION": "manav_onbellek_deneme"}}
        with override_settings(CACHES=cache_conf):
            from importlib import import_module
            mig = import_module("siparis.migrations.0004_onbellek_tablosu")
            from types import SimpleNamespace
            mig.create_cache_table(None, SimpleNamespace(connection=connection))
            self.assertIn("manav_onbellek_deneme", connection.introspection.table_names())


class ClientIpTests(TestCase):
    """Render'da uygulama her isteği 127.0.0.1'den görür; gerçek adres CF-Connecting-IP'de gelir."""

    def setUp(self):
        from django.core.cache import cache
        cache.clear()

    def test_trusted_header_used_when_configured(self):
        from django.test import RequestFactory, override_settings
        from .access import client_ip
        rf = RequestFactory()
        req = rf.get("/", REMOTE_ADDR="127.0.0.1", HTTP_CF_CONNECTING_IP="88.230.10.20",
                     HTTP_X_FORWARDED_FOR="203.0.113.7, 88.230.10.20")
        with override_settings(CLIENT_IP_HEADER="HTTP_CF_CONNECTING_IP"):
            self.assertEqual(client_ip(req), "88.230.10.20")
            bad = rf.get("/", REMOTE_ADDR="127.0.0.1", HTTP_CF_CONNECTING_IP="kotu; drop")
            self.assertEqual(client_ip(bad), "127.0.0.1")  # bozuk değer anahtar olmaz
        with override_settings(CLIENT_IP_HEADER=""):
            self.assertEqual(client_ip(req), "127.0.0.1")  # Render dışında başlığa güvenilmez

    def test_signup_limit_is_per_visitor_not_sitewide(self):
        from django.test import override_settings
        from .views import REGISTER_LIMIT_PER_HOUR
        with override_settings(CLIENT_IP_HEADER="HTTP_CF_CONNECTING_IP"):
            for i in range(REGISTER_LIMIT_PER_HOUR):
                Client(HTTP_CF_CONNECTING_IP="88.230.10.20").post(reverse("kayit"), {
                    "name": f"Lokanta {i}", "phone": "0532 123 45 67", "username": f"lokanta{i}", "password": "Lahana-2026"})
            r = Client(HTTP_CF_CONNECTING_IP="88.230.10.20").post(reverse("kayit"), {
                "name": "Lokanta 99", "phone": "0532 123 45 67", "username": "lokanta99", "password": "Lahana-2026"})
            self.assertContains(r, "Çok fazla kayıt denemesi", status_code=400)
            # Başka bir restoran (başka adres) aynı saatte kayıt olabilmeli: sınır tüm site için ortak değil.
            r = Client(HTTP_CF_CONNECTING_IP="78.160.1.2").post(reverse("kayit"), {
                "name": "Başka Lokanta", "phone": "0532 123 45 67", "username": "baskalokanta", "password": "Lahana-2026"})
            self.assertContains(r, "Kaydınız alındı")

    def test_login_lockout_of_one_visitor_does_not_lock_others(self):
        from django.test import override_settings
        User.objects.create_user("karakoy", password=PASSWORD)
        with override_settings(CLIENT_IP_HEADER="HTTP_CF_CONNECTING_IP"):
            saldirgan = Client(HTTP_CF_CONNECTING_IP="203.0.113.50")
            for _ in range(5):
                saldirgan.post(reverse("giris"), {"username": "karakoy", "password": "yanlis-sifre-1"})
            self.assertEqual(saldirgan.post(reverse("giris"), {"username": "karakoy", "password": PASSWORD}).status_code, 429)
            restoran = Client(HTTP_CF_CONNECTING_IP="88.230.10.20")
            self.assertEqual(restoran.post(reverse("giris"), {"username": "karakoy", "password": PASSWORD}).status_code, 302)


class ResponsiveLayoutTests(Base):
    def test_header_and_tables_have_phone_layout_hooks(self):
        from pathlib import Path
        admin = self.c_admin.get(reverse("yonetim_panel")).content.decode()
        self.assertIn(" yonetici\"", admin)  # telefonda iki satırlı menü için
        self.assertRegex(admin, r'</nav>\s*<form method="post" action="/cikis/" class="inline cikis"')  # Çıkış menünün dışında
        self.assertIn("↑ Sıraya dön", self.c_admin.get(reverse("yonetim_siparis", args=[
            self.submit(self.c_fis, {self.item(self.fis, "Patates"): "4"}, self.key(self.c_fis)) and Order.objects.get().pk])).content.decode())
        self.assertIn('class="catalog simple kartli"', self.c_admin.get(reverse("yonetim_urunler")).content.decode())
        self.assertIn('class="orders musteri-tablo"', self.c_admin.get(reverse("yonetim_subeler")).content.decode())
        self.assertIn('class="catalog kartli genis"', self.c_admin.get(reverse("yonetim_katalog", args=[self.fis.pk])).content.decode())
        css = (Path(__file__).resolve().parent / "static" / "siparis" / "app.css").read_text()
        for rule in ("table.kartli tbody tr", ".slip-table.purchase tbody tr", "body.yonetici .nav", "body:not(.yonetici) .nav"):
            self.assertIn(rule, css)
        musteri = self.c_fis.get(reverse("siparis_yeni")).content.decode()
        self.assertNotIn(" yonetici\"", musteri)


class HealthEndpointTests(TestCase):
    def test_health_is_fast_and_touches_no_database(self):
        with self.assertNumQueries(0):
            r = Client().get("/saglik/")
        self.assertEqual((r.status_code, r.content), (200, b"ok"))
        self.assertEqual(r["Cache-Control"], "no-store")


class KeepAwakeConfigTests(TestCase):
    def _conf(self):
        import importlib.util
        from pathlib import Path
        path = Path(__file__).resolve().parent.parent / "gunicorn.conf.py"
        spec = importlib.util.spec_from_file_location("gunicorn_conf_test", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    def test_starts_only_on_render_and_pings_health(self):
        import os
        from unittest import mock
        mod = self._conf()
        self.assertLess(mod.ARALIK_DAKIKA, 15)  # Render 15 dakikada uyutur
        log = mock.Mock()
        with mock.patch.dict(os.environ, {"RENDER_EXTERNAL_HOSTNAME": "", "UYANIK_TUT": "1"}), \
                mock.patch.object(mod.threading, "Thread") as T:
            mod.when_ready(mock.Mock(log=log))
            T.assert_not_called()  # yerelde çalışmaz
        with mock.patch.dict(os.environ, {"RENDER_EXTERNAL_HOSTNAME": "manav-siparis.onrender.com", "UYANIK_TUT": "1"}), \
                mock.patch.object(mod.threading, "Thread") as T:
            mod.when_ready(mock.Mock(log=log))
            self.assertEqual(T.call_args.kwargs["args"][0], "https://manav-siparis.onrender.com/saglik/")
            T.return_value.start.assert_called_once()
        with mock.patch.dict(os.environ, {"RENDER_EXTERNAL_HOSTNAME": "x.onrender.com", "UYANIK_TUT": "0"}), \
                mock.patch.object(mod.threading, "Thread") as T:
            mod.when_ready(mock.Mock(log=log))
            T.assert_not_called()  # UYANIK_TUT=0 ile kapanır
        self.assertIsNone(mod.yokla("http://127.0.0.1:9/saglik/", timeout=1))  # hata siteyi çökertmez


class LaunchPolishTests(Base):
    def test_restaurant_sees_alindi_admin_sees_yeni(self):
        self.submit(self.c_fis, {self.item(self.fis, "Patates"): "4"}, self.key(self.c_fis))
        o = Order.objects.get()
        self.assertContains(self.c_fis.get(reverse("siparis_gecmis")), "Alındı")
        self.assertContains(self.c_fis.get(reverse("siparis_detay", args=[o.pk])), "Alındı")
        self.assertContains(self.c_admin.get(reverse("yonetim_panel")), "Yeni")

    def test_logout_asks_and_app_icon_present(self):
        html = self.c_fis.get(reverse("siparis_yeni")).content.decode()
        self.assertIn("Çıkış yapılsın mı?", html)
        self.assertIn("manifest.webmanifest", html)
        self.assertIn('rel="apple-touch-icon"', html)

    def test_manav_phone_on_login_when_set(self):
        from django.test import override_settings
        self.assertContains(Client().get(reverse("giris")), "manavınızı arayın")
        with override_settings(MANAV_TELEFON="0532 111 22 33", MANAV_ADI="Ali"):
            r = Client().get(reverse("giris"))
            self.assertContains(r, 'href="tel:05321112233"')
            self.assertContains(r, "Ali · 0532 111 22 33")


class FinalPassTests(Base):
    """Yayın öncesi kabul testinde bulunanlar."""

    def _order(self, client, branch, name, qty, date=None):
        self.submit(client, {self.item(branch, name): qty}, self.key(client), date=date)
        return Order.objects.order_by("-id").first()

    def test_same_day_second_order_is_flagged_for_manav(self):
        a = self._order(self.c_fis, self.fis, "Patates", "4")
        b = self._order(self.c_fis, self.fis, "Domates", "2")
        self._order(self.c_sushi, self.sushi, "Patates", "1")
        html = self.c_admin.get(reverse("yonetim_panel")).content.decode()
        self.assertEqual(html.count("Aynı gün 2 sipariş"), 2)  # yalnızca Fişekhane'nin iki siparişi
        r = self.c_admin.get(reverse("yonetim_siparis", args=[a.pk]))
        self.assertContains(r, "teslimli 2 sipariş var")
        self.assertContains(r, f'href="{reverse("yonetim_siparis", args=[b.pk])}')
        # Biri teslim edilince uyarı kalkar
        self.c_admin.post(reverse("yonetim_siparis_durum", args=[b.pk]), {"status": "teslim"})
        self.assertNotContains(self.c_admin.get(reverse("yonetim_siparis", args=[a.pk])), "teslimli 2 sipariş var")

    def test_delivered_list_shows_when_delivered(self):
        o = self._order(self.c_fis, self.fis, "Patates", "4")
        self.c_admin.post(reverse("yonetim_siparis_durum", args=[o.pk]), {"status": "teslim"})
        html = self.c_admin.get(reverse("yonetim_panel") + "?liste=teslim").content.decode()
        self.assertIn("Teslim edildi", html)
        self.assertIn("sira-tamam", html)
        self.assertIn("Filtrele", html)
        self.assertNotIn(">Süz<", html)

    def test_new_password_lifts_login_lock(self):
        c = Client()
        for _ in range(5):
            c.post("/giris/", {"username": "fisekhane", "password": "yanlis-sifre"})
        self.assertEqual(c.post("/giris/", {"username": "fisekhane", "password": PASSWORD}).status_code, 429)
        self.c_admin.post(reverse("yonetim_sube", args=[self.fis.pk]), {"action": "password", "password": "Yeni-Sebze-2027"})
        r = c.post("/giris/", {"username": "fisekhane", "password": "Yeni-Sebze-2027"})
        self.assertEqual(r.status_code, 302)

    def test_password_error_in_turkish(self):
        r = self.c_admin.post(reverse("yonetim_sube", args=[self.fis.pk]), {"action": "password", "password": "fisekhane1"})
        self.assertContains(r, "kullanıcı adına çok benziyor")

    def test_closed_account_has_open_button_on_top(self):
        self.c_admin.post(reverse("yonetim_sube", args=[self.fis.pk]), {"action": "deactivate"})
        html = self.c_admin.get(reverse("yonetim_sube", args=[self.fis.pk])).content.decode()
        self.assertEqual(html.count('value="activate"'), 1)
        self.assertLess(html.index('value="activate"'), html.index("Şifreyi değiştir"))
        self.c_admin.post(reverse("yonetim_sube", args=[self.fis.pk]), {"action": "activate"})
        self.fis.user.refresh_from_db()
        self.assertTrue(self.fis.user.is_active)

    def test_readding_removed_product_reuses_it(self):
        from .catalog import remove_standard
        from .models import Product
        p = Product.objects.get(name="Patates")
        remove_standard(p)
        self.assertEqual(add_standard([("patates", None)]), 1)
        p.refresh_from_db()
        self.assertTrue(p.in_standard_list)
        self.assertEqual(Product.objects.filter(name__iexact="patates").count(), 1)
        self.assertTrue(self.item(self.fis, "Patates").is_active)

    def test_purchasing_merges_same_customer_parts(self):
        self._order(self.c_fis, self.fis, "Patates", "4")
        self._order(self.c_fis, self.fis, "Patates", "1,5")
        row = next(r for r in purchasing_rows(self.tomorrow) if r.product.name == "Patates")
        self.assertEqual(row.parts, [("Fişekhane", Decimal("5.5"), "kg")])
        self.assertEqual(row.total, Decimal("5.5"))

    def test_very_large_kg_is_flagged_on_slip_excel_and_purchasing(self):
        o = self._order(self.c_fis, self.fis, "Patates", "500")
        self.assertContains(self.c_admin.get(reverse("yonetim_siparis", args=[o.pk])), "(!) teyit et")
        ws = load_workbook(BytesIO(self.c_admin.get(reverse("yonetim_siparis_excel", args=[o.pk])).content)).active
        self.assertTrue(any("(!) teyit et" in str(c.value or "") for row in ws.iter_rows() for c in row))
        r = self.c_admin.get(reverse("yonetim_satin_alma") + f"?tarih={self.tomorrow.isoformat()}")
        self.assertContains(r, "(!) teyit edin")
        self.assertContains(r, "A4")

    def test_order_form_knows_today_and_favicon_works(self):
        html = self.c_fis.get(reverse("siparis_yeni")).content.decode()
        self.assertIn(f'data-bugun="{timezone.localdate().isoformat()}"', html)
        r = Client().get("/favicon.ico")
        self.assertEqual(r.status_code, 302)
        self.assertIn("ikon-192.png", r["Location"])


class ToplamSiparislerTests(Base):
    """Manav sabah mal almadan günün toplamını görsün: hangi üründen toplam ne kadar."""

    def _at(self, hour):
        from datetime import datetime
        from unittest import mock
        now = timezone.make_aware(datetime.combine(timezone.localdate(), datetime.min.time()).replace(hour=hour))
        return mock.patch("siparis.views_admin.timezone.localtime", return_value=now)

    def test_morning_shows_today_afternoon_shows_tomorrow(self):
        today = timezone.localdate()
        with self._at(9):
            r = self.c_admin.get(reverse("yonetim_satin_alma"))
        self.assertEqual(r.context["date"], today)
        with self._at(15):
            r = self.c_admin.get(reverse("yonetim_satin_alma"))
        self.assertEqual(r.context["date"], today + timedelta(days=1))

    def test_totals_per_product_with_day_counts_and_tick_rows(self):
        self.submit(self.c_fis, {self.item(self.fis, "Patates"): "4", self.item(self.fis, "Domates"): "2,5"}, self.key(self.c_fis))
        self.submit(self.c_sushi, {self.item(self.sushi, "Patates"): "3"}, self.key(self.c_sushi))
        html = self.c_admin.get(reverse("yonetim_satin_alma") + f"?tarih={self.tomorrow.isoformat()}").content.decode()
        self.assertIn("TOPLAM SİPARİŞLER", html)
        self.assertNotIn("Hal", html)
        self.assertIn("Yarın <small>(2 sipariş)</small>", html)
        self.assertIn("Bugün <small>(0 sipariş)</small>", html)
        self.assertRegex(html, r'<td class="c-name">Patates</td><td class="num c-qty">7</td><td class="c-unit">kg</td>')
        self.assertRegex(html, r'<td class="c-name">Domates</td><td class="num c-qty">2,5</td>')
        self.assertEqual(html.count('class="hal-tik"'), 2)
        self.assertIn("Alınan:", html)

    def test_empty_day_points_to_the_day_with_orders(self):
        self.submit(self.c_fis, {self.item(self.fis, "Patates"): "4"}, self.key(self.c_fis))
        today = timezone.localdate()
        r = self.c_admin.get(reverse("yonetim_satin_alma") + f"?tarih={today.isoformat()}")
        self.assertContains(r, "Yarın için 1 sipariş var")

    def test_easy_to_find_from_menu_and_orders_page(self):
        html = self.c_admin.get(reverse("yonetim_panel")).content.decode()
        self.assertIn(">Toplam siparişler</a>", html)
        self.assertIn("Toplam siparişler: hangi üründen ne kadar", html)
        r = self.c_admin.get(reverse("yonetim_satin_alma_excel") + f"?tarih={self.tomorrow.isoformat()}")
        self.assertIn("toplam-siparisler-", r["Content-Disposition"])
        self.assertEqual(load_workbook(BytesIO(r.content)).active["A1"].value, "TOPLAM SİPARİŞLER")


class ProductListFileTests(TestCase):
    def test_saved_product_list_loads_once(self):
        from .models import Product
        out = StringIO()
        call_command("urun_listesi_yukle", stdout=out)
        self.assertIn("61 ürün eklendi", out.getvalue())
        self.assertEqual(Product.objects.get(name="Taze soğan").unit, "bag")
        out = StringIO()
        call_command("urun_listesi_yukle", stdout=out)
        self.assertIn("0 ürün eklendi", out.getvalue())

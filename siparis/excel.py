"""Gerçek .xlsx dosyaları (openpyxl). Miktar hücreleri sayısal tutulur."""

from decimal import Decimal
from io import BytesIO
from urllib.parse import quote

from django.http import HttpResponse
from django.utils import timezone
from django.utils.formats import date_format
from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Alignment, Border, Font, Side
from openpyxl.worksheet.page import PageMargins

from .services import BIG_KG
from .units import format_quantity, tr_upper, unit_label

THIN = Side(style="thin", color="000000")


def _safe_text(cell):
    """Metin hücresini her zaman düz metin olarak kaydeder. Aksi halde "=" ile başlayan bir
    ürün adı ya da müşteri notu Excel'de formül olarak çalışabilir (formül enjeksiyonu)."""
    if isinstance(cell.value, str):
        cell.data_type = "s"
    return cell


def _cell(ws, row, column, value):
    if isinstance(value, str):
        # Excel'in kabul etmediği kontrol karakterleri (ör. notta \x01) atılır; yoksa openpyxl hata
        # verir ve o günün bütün fiş/satın alma dosyaları indirilemezdi.
        value = ILLEGAL_CHARACTERS_RE.sub("", value)
    return _safe_text(ws.cell(row=row, column=column, value=value))
BOX = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)


def _num(value: Decimal):
    """Decimal -> Excel sayısı; tam sayılar int olarak yazılır."""
    value = Decimal(value).normalize()
    if value == value.to_integral_value():
        return int(value), "0"
    decimals = -value.as_tuple().exponent
    return float(value), "0." + "0" * decimals


def _response(wb: Workbook, filename: str) -> HttpResponse:
    buf = BytesIO()
    wb.save(buf)
    resp = HttpResponse(
        buf.getvalue(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    ascii_name = filename.encode("ascii", "ignore").decode() or "dosya.xlsx"
    resp["Content-Disposition"] = f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(filename)}"
    return resp


def _ascii_slug(s: str) -> str:
    table = str.maketrans("çğıöşüÇĞİÖŞÜ", "cgiosuCGIOSU")
    out = "".join(c if c.isalnum() else "-" for c in s.translate(table).lower())
    return "-".join(p for p in out.split("-") if p)


def _page_setup(ws):
    ws.page_setup.orientation = "portrait"
    ws.page_setup.paperSize = ws.PAPERSIZE_A4
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.page_margins = PageMargins(left=0.5, right=0.5, top=0.6, bottom=0.6)


# --- Hazırlama fişi: manavın kendi Excel'i ve 80 mm fiş yazıcısı düzeni -------------
#
# Manavın mevcut dosyasındaki gibi: dar bir tablo, en üstte şube adı, bir boş satır,
# sonra her satırda bir ürün ve sağda boş işaretleme sütunu. Ürün adı ve miktar ayrı
# hücrelerdedir; miktar hücresi SAYIDIR, birim yalnızca sayı biçimiyle gösterilir
# (ör. 1,5 hücresi "1,5 kg" diye görünür).

SLIP_FONT = "Calibri"


def _qty_format(value: Decimal, unit_code: str) -> str:
    _, base = _num(value)
    label = unit_label(unit_code).replace('"', "")
    return f'{base}" {label}"'


def _line_count(text, per_line: int) -> int:
    """Metnin hücrede kaç satıra kaydırılacağının tahmini (kelime kelime; satırdan uzun kelime bölünür).

    Satır yüksekliği elle verilen hücrelerde Excel yüksekliği kendisi büyütmez; uzun ürün adının ya da
    çok satırlı notun ikinci satırı kesilmesin diye yükseklik bu sayıya göre verilir.
    """
    total = 0
    for para in str(text).split("\n"):
        lines, used = 1, 0
        for word in para.split():
            w = len(word)
            if used and used + 1 + w <= per_line:
                used += 1 + w
                continue
            if used:
                lines += 1
            extra, used = divmod(w, per_line)
            if used == 0:
                extra, used = extra - 1, per_line
            lines += extra
        total += lines
    return max(total, 1)


def _per_line(text, normal: int, upper: int) -> int:
    """BÜYÜK HARFLE yazılmış ad daha geniş yer kaplar."""
    return upper if text == text.upper() else normal


def _thermal_setup(ws, last_row):
    ws.column_dimensions["A"].width = 24  # ürün
    ws.column_dimensions["B"].width = 11  # miktar
    ws.column_dimensions["C"].width = 7   # işaret
    ws.page_setup.orientation = "portrait"
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.page_margins = PageMargins(left=0.1, right=0.1, top=0.15, bottom=0.15, header=0, footer=0)
    ws.print_area = f"A1:C{last_row}"
    ws.sheet_view.showGridLines = False


def _slip_block(ws, order, r: int) -> int:
    """Bir siparişin fişini r. satırdan başlayarak yazar; sonraki boş satırı döndürür."""
    def boxed(row, height=None):
        for col in (1, 2, 3):
            ws.cell(row=row, column=col).border = BOX
        if height:
            ws.row_dimensions[row].height = height

    title = _cell(ws, r, 1, tr_upper(order.branch_name))
    title.font = Font(name=SLIP_FONT, size=14, bold=True)
    title.alignment = Alignment(wrap_text=True, vertical="center")  # uzun müşteri adı kesilmesin
    ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=2)
    boxed(r, max(24, 19 * _line_count(title.value, 24) + 5))
    r += 1
    info = _cell(ws, r, 1, f"Teslim: {date_format(order.delivery_date, 'j F Y l')} · No {order.number}")
    info.font = Font(name=SLIP_FONT, size=11, bold=True)
    ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=2)
    boxed(r)
    r += 1
    for line in order.lines.all():
        qty, _ = _num(line.quantity)
        # Çok yüksek kg (ör. gram yerine "500" yazılmış) fişte göze çarpsın: hazırlayan teyit etsin.
        big = line.unit == "kg" and line.quantity >= BIG_KG
        name = _cell(ws, r, 1, f"{line.product_name} (!) teyit et" if big else line.product_name)
        q = _cell(ws, r, 2, qty)
        q.number_format = _qty_format(line.quantity, line.unit)
        name.font = Font(name=SLIP_FONT, size=12)
        q.font = Font(name=SLIP_FONT, size=12, bold=True)
        q.alignment = Alignment(horizontal="right", vertical="center")
        name.alignment = Alignment(wrap_text=True, vertical="center")
        boxed(r, max(20, 16 * _line_count(name.value, _per_line(name.value, 20, 17)) + 4))
        r += 1
    if order.note:
        n = _cell(ws, r, 1, f"Not: {order.note}")
        n.font = Font(name=SLIP_FONT, size=11, italic=True)
        n.alignment = Alignment(wrap_text=True, vertical="top")
        ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=3)
        boxed(r, max(20, 15 * _line_count(n.value, 44) + 5))  # alt alta yazılmış not satırları da sayılır
        r += 1
    for _ in range(3):  # elle ekleme için boş satırlar (kâğıttaki gibi)
        boxed(r, 20)
        r += 1
    return r


def picking_slip_xlsx(order) -> HttpResponse:
    wb = Workbook()
    ws = wb.active
    ws.title = "Fiş"
    last = _slip_block(ws, order, 1) - 1
    _thermal_setup(ws, last)
    fname = f"hazirlama-fisi-{_ascii_slug(order.branch_name)}-{order.number}-{order.delivery_date.isoformat()}.xlsx"
    return _response(wb, fname)


def daily_slips_xlsx(delivery_date, orders) -> HttpResponse:
    """Bir teslim gününün tüm fişleri alt alta; her fişten sonra sayfa sonu (yazıcı keser)."""
    from openpyxl.worksheet.pagebreak import Break

    wb = Workbook()
    ws = wb.active
    ws.title = "Fişler"
    r = 1
    for i, order in enumerate(orders):
        r = _slip_block(ws, order, r)
        if i < len(orders) - 1:
            ws.row_breaks.append(Break(id=r - 1))
    _thermal_setup(ws, max(r - 1, 1))
    return _response(wb, f"fisler-{delivery_date.isoformat()}.xlsx")


def purchasing_xlsx(delivery_date, rows) -> HttpResponse:
    wb = Workbook()
    ws = wb.active
    ws.title = "Satın alma listesi"
    _page_setup(ws)
    for col, w in zip("ABCDE", [6, 30, 12, 10, 50]):
        ws.column_dimensions[col].width = w
    ws["A1"] = "GÜNLÜK SATIN ALMA LİSTESİ"
    ws["A1"].font = Font(size=16, bold=True)
    ws.merge_cells("A1:E1")
    ws["A2"] = f"Teslim tarihi: {date_format(delivery_date, 'j F Y, l')}"
    ws["A2"].font = Font(size=12, bold=True)
    ws.merge_cells("A2:E2")
    r = 4
    for col, title in enumerate(["Sıra", "Ürün", "Toplam", "Birim", "Müşterilere göre"], start=1):
        c = _cell(ws, r, col, title)
        c.font = Font(bold=True)
        c.border = BOX
    for i, row in enumerate(rows, start=1):
        r += 1
        qty, fmt = _num(row.total)
        parts = ", ".join(f"{b}: {format_quantity(q)} {unit_label(u)}" for b, q, u in row.parts)
        cells = [
            _cell(ws, r, 1, i),
            _cell(ws, r, 2, row.product.name),
            _cell(ws, r, 3, qty),
            _cell(ws, r, 4, row.unit),
            _cell(ws, r, 5, parts),
        ]
        cells[2].number_format = fmt
        cells[1].alignment = Alignment(wrap_text=True)  # uzun ürün adı kesilmesin
        cells[4].alignment = Alignment(wrap_text=True)
        for c in cells:
            c.border = BOX
    return _response(wb, f"satin-alma-listesi-{delivery_date.isoformat()}.xlsx")

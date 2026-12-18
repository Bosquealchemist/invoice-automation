"""TEMU buyer tax invoices (our sales invoices to TEMU customers).

Seller Center > Finances > Tax document library > Buyer tax invoice gives, per
store and date range, a zip of PDF invoices named after the invoice number
(INV-ES-5644628-2026-10.pdf). The PDFs have no text layer, so they are read
with the Windows OCR (see ocr.py).

`import_downloads()` takes every such zip from the Downloads folder, files each
new invoice under Facturas/TEMU Ventas/<store>/<YYYY-MM>/, records it in the
sales_invoices / sales_lines tables and moves the zip into data/ (the PDFs hold
customer names and addresses, so nothing of them goes to Git or to the Sheet
except amounts, dates and the PO).

The store is found from the PO (TEMU orders reports carry the store); the
number in the invoice prefix (INV-ES-<seller id>-...) is remembered per store,
so later invoices of the same store are recognised even before their order
appears in a report."""
import json
import re
import shutil
import zipfile
from datetime import date, datetime
from pathlib import Path

from .config import DATA_DIR, INVOICE_DIR

SALES_DIR = INVOICE_DIR / "TEMU Ventas"
ZIP_DIR = DATA_DIR / "temu_invoice_zips"
LOCAL = DATA_DIR / "local.json"
ZIP_GLOB = "*-invoice*.zip"          # 2026-12-02-2026-12-15-invoice.zip, ...-invoice (1).zip

SCHEMA = """
CREATE TABLE IF NOT EXISTS sales_invoices (
  invoice_no TEXT PRIMARY KEY, store TEXT, po TEXT, order_date TEXT, invoice_date TEXT,
  items_net REAL, ship_net REAL, net REAL, vat REAL, total REAL, kind TEXT,
  file_path TEXT, added_at TEXT, synced INTEGER DEFAULT 0, store_synced TEXT);
CREATE TABLE IF NOT EXISTS sales_lines (
  invoice_no TEXT, line_no INTEGER, description TEXT, qty REAL, unit_net REAL,
  vat_rate REAL, unit_gross REAL, amount_gross REAL,
  PRIMARY KEY (invoice_no, line_no));
"""

MONTHS = {"ene": 1, "feb": 2, "mar": 3, "abr": 4, "may": 5, "jun": 6, "jul": 7, "ago": 8,
          "sep": 9, "sept": 9, "set": 9, "oct": 10, "nov": 11, "dic": 12,
          "jan": 1, "apr": 4, "aug": 8, "dec": 12}
MONEY = r"(-?\d{1,3}(?:[.\s]\d{3})*,\d{2}|-?\d+,\d{2})\s?€"


def ensure_schema(con):
    con.executescript(SCHEMA)


def _money(s):
    return round(float(re.sub(r"[.\s]", "", s).replace(",", ".")), 2)


def _date(s):
    m = re.search(r"(\d{1,2})\s+([A-Za-zé]{3,5})\.?\s+(\d{4})", s or "")
    if m:
        k = m[2].lower()
        mon = MONTHS.get(k) or MONTHS.get(k[:3])
        if mon:
            return date(int(m[3]), mon, int(m[1])).isoformat()
    m = re.search(r"(\d{1,2})/(\d{1,2})/(\d{4})", s or "")
    return date(int(m[3]), int(m[2]), int(m[1])).isoformat() if m else None


_M = r"(-?\d{1,3}(?:[.\s]\d{3})*,\d{2}|-?\d+,\d{2})\s?€"
# the price without VAT is sometimes lost by OCR: it is then worked out from the price with VAT
ITEM = re.compile(r"^(?P<desc>.*?)\s+(?P<qty>-?\d+)\s+(?:" + _M.replace("(", "(?P<net>", 1) + r"\s+)?(?P<rate>\d{1,2})\s?%\s+"
                  + _M.replace("(", "(?P<gross>", 1) + r"\s+" + _M.replace("(", "(?P<sub>", 1) + r"$")
SHIP = re.compile(r"^(?:Env[ií]o|Gastos de env[ií]o|Shipping)\s+" + MONEY + r"\s+" + MONEY + r"(?:\s+" + MONEY + r")?$",
                  re.I)
VAT_ROW = re.compile(r"^(\d{1,2})\s?%\s+" + MONEY + r"\s+" + MONEY + r"$")
STOP = re.compile(r"^(Total de la factura|Tasa de IVA|\d/\d$|Total\s)", re.I)


def parse(text):
    """Header, VAT totals and item lines of one buyer tax invoice (OCR text)."""
    t = text.replace("\u20ac", "€")
    t = re.sub(r"(\d) +,(\d{2})", r"\1,\2", t)            # OCR: "-1 ,97€" -> "-1,97€"
    # OCR splits digits in the VAT summary ("21% 1 2,17€"); there is no quantity column there
    t = re.sub(r"(?m)^((?:\d{1,2}\s?%|Total)\s+-?)(\d) (\d+,\d{2}\s?€)", r"\1\2\3", t)
    one = lambda pat: (m[1].strip() if (m := re.search(pat, t, re.I | re.M)) else None)
    inv = {}
    no = one(r"N[úu]mero de factura:\s*([^\n]+)") or one(r"Invoice (?:number|no\.?):\s*([^\n]+)")
    inv["invoice_no"] = re.sub(r"\s+", "", no or "") or None
    po_line = one(r"ID de pedido:\s*([^\n]+?)(?:\s+Fecha de factura|$)") or one(r"Order ID:\s*([^\n]+?)(?:\s+Invoice|$)")
    m = re.search(r"PO-\d{3}-\d{10,}", re.sub(r"\s+", "", po_line or ""))
    inv["po"] = m[0] if m else None
    inv["order_date"] = _date(one(r"Fecha del pedido:\s*([^\n]+)") or one(r"Order date:\s*([^\n]+)"))
    inv["invoice_date"] = _date(one(r"Fecha de factura[^:\n]*:\s*([^\n]+)") or one(r"Fecha de la nota de cr[ée]dito:\s*([^\n]+)")
                                or one(r"Invoice date[^:\n]*:\s*([^\n]+)"))
    tot = (one(r"Total de la (?:factura|nota de cr[ée]dito):\s*" + MONEY)
           or one(r"^Total de la (?:factura de impuestos|nota de cr[ée]dito)\s+" + MONEY) or one(r"Invoice total:\s*" + MONEY))
    inv["total"] = _money(tot) if tot else None
    m = re.search(r"Nota de cr[ée]dito para la\s+([A-Z]+-[A-Z]{2}-[\d-]+)", t)
    inv["refunds"] = m[1] if m else None
    credit = bool(re.search(r"rectificativa|abono|nota de cr[ée]dito|credit note", t, re.I)) \
        or (inv["invoice_no"] or "").upper().startswith(("CN", "RECT"))
    inv["kind"] = "abono" if credit else "factura"

    lines, ship_net, vat_rows, net_vat = [], 0.0, [], None
    rows = [r.strip() for r in t.splitlines()]
    cur = None
    for r in rows:
        if (m := SHIP.match(r)):
            ship_net += _money(m[1])
            cur = None
            continue
        if (m := ITEM.match(r)) and not r.lower().startswith(("total", "tasa")):
            gross, rate = _money(m["gross"]), float(m["rate"])
            cur = {"description": m["desc"].strip(), "qty": float(m["qty"]),
                   "unit_net": _money(m["net"]) if m["net"] else round(gross / (1 + rate / 100), 2),
                   "vat_rate": rate, "unit_gross": gross, "amount_gross": _money(m["sub"])}
            lines.append(cur)
            continue
        if (m := VAT_ROW.match(r)):
            vat_rows.append((_money(m[2]), _money(m[3])))
            cur = None
            continue
        if (m := re.match(r"^Total\s+" + MONEY + r"\s+" + MONEY + r"$", r)):
            net_vat = (_money(m[1]), _money(m[2]))
            cur = None
            continue
        if cur is not None:
            if STOP.match(r) or not r:
                cur = None
            else:
                cur["description"] = (cur["description"] + " " + r).strip()
    if net_vat is None and vat_rows:
        net_vat = (round(sum(a for a, _ in vat_rows), 2), round(sum(b for _, b in vat_rows), 2))
    inv["net"], inv["vat"] = net_vat if net_vat else (None, None)
    if inv["total"] is None and net_vat:
        inv["total"] = round(sum(net_vat), 2)
    # OCR check: net + VAT must equal the total. If not, and every line has the same VAT
    # rate, base and VAT are worked out from the total (the most reliably read figure).
    if inv["total"] is not None and (inv["net"] is None or abs(inv["net"] + inv["vat"] - inv["total"]) > 0.02):
        rates = {l["vat_rate"] for l in lines} | {float(r) for r in re.findall(r"(?m)^(\d{1,2})\s?%\s", t)}
        if len(rates) == 1:
            r = rates.pop()
            inv["net"] = round(inv["total"] / (1 + r / 100), 2)
            inv["vat"] = round(inv["total"] - inv["net"], 2)
        else:
            inv["net"] = inv["vat"] = None
    inv["ship_net"] = round(ship_net, 2)
    inv["items_net"] = round(inv["net"] - ship_net, 2) if inv["net"] is not None else None
    if credit:
        for k in ("net", "vat", "total", "items_net", "ship_net"):
            if inv[k]:
                inv[k] = -abs(inv[k])
    for ln in lines:
        ln["description"] = re.sub(r"\s+", " ", ln["description"])[:300]
    return inv, lines


def read(path):
    """OCR + parse one PDF. OCR now and then drops a whole line; if the PO line is
    the one lost, the page is read again at other resolutions."""
    from .common import pdf_text
    inv, lines = parse(pdf_text(path))
    if not inv["po"]:
        from .ocr import pdf_ocr_region
        for scale in (3.0, 2.0, 4.0):
            txt = pdf_ocr_region(path, (0, 0.15, 0.55, 0.32), scale=scale)   # the "Información del pedido" block
            m = re.search(r"PO-\d{3}-\d{10,}", re.sub(r"(?<=\d) (?=\d)", "", txt))
            if m:
                inv["po"] = m[0]
                break
    return inv, lines


# ---------------------------------------------------------------- store lookup
def _local():
    try:
        return json.loads(LOCAL.read_text("utf-8"))
    except Exception:
        return {}


def _seller_id(invoice_no):
    m = re.match(r"[A-Z]+-[A-Z]{2}-(\d+)-", invoice_no or "")
    return m[1] if m else None


def _store_for(con, inv):
    sid = _seller_id(inv["invoice_no"])
    if inv.get("po"):
        r = con.execute("SELECT store FROM temu_orders WHERE po=? AND store IS NOT NULL LIMIT 1", (inv["po"],)).fetchone()
        if r and r[0]:
            if sid:
                cfg = _local()
                ids = cfg.setdefault("temu_seller_ids", {})
                if ids.get(sid) != r[0]:
                    ids[sid] = r[0]
                    LOCAL.write_text(json.dumps(cfg, ensure_ascii=False, indent=1), "utf-8")
            return r[0]
    return _local().get("temu_seller_ids", {}).get(sid or "", None)


# ---------------------------------------------------------------- import
def _po_from_orders(con, inv, lines, store_name):
    """Last resort when OCR lost the PO line: the order of that store placed that
    day whose product title best matches the invoiced product (not already invoiced)."""
    if not inv.get("order_date") or not lines:
        return None
    from difflib import SequenceMatcher
    from .temu import _norm
    want = _norm(lines[0]["description"])[:120]
    best, best_s = None, 0.0
    for po, title in con.execute("""SELECT po, title FROM temu_orders WHERE store=? AND order_date=?
                                    AND po NOT IN (SELECT po FROM sales_invoices WHERE po IS NOT NULL AND kind='factura')""",
                                 (store_name, inv["order_date"])):
        s = SequenceMatcher(None, want, _norm(title)[:120]).ratio()
        if s > best_s:
            best, best_s = po, s
    return best if best_s >= 0.6 else None


def _has(con, invoice_no):
    return con.execute("SELECT 1 FROM sales_invoices WHERE invoice_no=?", (invoice_no,)).fetchone() is not None


def import_pdf(con, pdf_bytes, name_hint):
    """OCR, parse and file one invoice PDF. Returns the invoice number or None if known."""
    hint = Path(name_hint).stem.replace(" ", "")
    if _has(con, hint):
        return None
    tmp = DATA_DIR / "_sale_tmp.pdf"
    tmp.write_bytes(pdf_bytes)
    inv, lines = read(tmp)
    # the file name is TEMU's own invoice number: trust it over OCR
    if re.match(r"^[A-Z]+-[A-Z]{2}-\d+-\d{4}-\d+$", hint):
        inv["invoice_no"] = hint
    inv["invoice_no"] = inv["invoice_no"] or hint
    if _has(con, inv["invoice_no"]):
        tmp.unlink(missing_ok=True)
        return None
    store_name = _store_for(con, inv) or "Tienda desconocida"
    if not inv["po"]:
        inv["po"] = _po_from_orders(con, inv, lines, store_name)
    month = (inv["invoice_date"] or datetime.now().date().isoformat())[:7]
    dest = SALES_DIR / store_name / month / f"{inv['invoice_date'] or 'sin-fecha'}_{inv['invoice_no']}.pdf"
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(tmp), dest)
    con.execute("""INSERT INTO sales_invoices (invoice_no, store, po, order_date, invoice_date, items_net, ship_net,
                   net, vat, total, kind, file_path, added_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (inv["invoice_no"], store_name, inv["po"], inv["order_date"], inv["invoice_date"], inv["items_net"],
                 inv["ship_net"], inv["net"], inv["vat"], inv["total"], inv["kind"], str(dest),
                 datetime.now().isoformat(timespec="seconds")))
    for i, ln in enumerate(lines, 1):
        con.execute("""INSERT OR REPLACE INTO sales_lines (invoice_no, line_no, description, qty, unit_net, vat_rate,
                       unit_gross, amount_gross) VALUES (?,?,?,?,?,?,?,?)""",
                    (inv["invoice_no"], i, ln["description"], ln["qty"], ln["unit_net"], ln["vat_rate"],
                     ln["unit_gross"], ln["amount_gross"]))
    con.commit()
    return inv["invoice_no"]


def import_zip(con, path):
    path = Path(path)
    new = []
    with zipfile.ZipFile(path) as z:
        for n in sorted(z.namelist()):
            if n.lower().endswith(".pdf"):
                r = import_pdf(con, z.read(n), Path(n).name)
                if r:
                    new.append(r)
    ZIP_DIR.mkdir(parents=True, exist_ok=True)
    dest = ZIP_DIR / f"{datetime.now():%Y%m%d_%H%M%S}_{path.name}"
    shutil.move(str(path), dest)
    return new


def import_downloads(con=None):
    """Import every buyer-invoice zip waiting in Downloads. Returns a summary."""
    from . import store
    con = con or store.db()
    ensure_schema(con)
    out = {"zips": 0, "new_invoices": 0, "unknown_store": 0, "unreadable": 0}
    for f in sorted((Path.home() / "Downloads").glob(ZIP_GLOB)):
        if not re.match(r"\d{4}-\d{2}-\d{2}-\d{4}-\d{2}-\d{2}-invoice", f.name):
            continue
        new = import_zip(con, f)
        out["zips"] += 1
        out["new_invoices"] += len(new)
    out["unknown_store"] = con.execute(
        "SELECT COUNT(*) FROM sales_invoices WHERE store='Tienda desconocida'").fetchone()[0]
    out["unreadable"] = con.execute("SELECT COUNT(*) FROM sales_invoices WHERE net IS NULL").fetchone()[0]
    fix_stores(con)
    return out


def fix_stores(con):
    """Invoices filed before their store was known: retry now (new orders reports may have arrived)."""
    for r in [dict(x) for x in con.execute("SELECT * FROM sales_invoices WHERE store='Tienda desconocida'")]:
        s = _store_for(con, r)
        if s:
            old = Path(r["file_path"])
            dest = SALES_DIR / s / old.parent.name / old.name
            dest.parent.mkdir(parents=True, exist_ok=True)
            if old.exists():
                shutil.move(str(old), dest)
            con.execute("UPDATE sales_invoices SET store=?, file_path=? WHERE invoice_no=?", (s, str(dest), r["invoice_no"]))
    con.commit()


def reparse(con=None, only_unsynced=True):
    """Read the filed PDFs again with the current parser (after a parser fix)."""
    from . import store
    con = con or store.db()
    q = "SELECT invoice_no, file_path FROM sales_invoices" + (" WHERE synced=0" if only_unsynced else "")
    n = 0
    for no, f in con.execute(q).fetchall():
        inv, lines = read(f)
        old = Path(f)
        if inv["invoice_date"] and old.name.startswith("sin-fecha_") and old.exists():
            dest = old.parent.parent / inv["invoice_date"][:7] / old.name.replace("sin-fecha", inv["invoice_date"])
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(old), dest)
            con.execute("UPDATE sales_invoices SET file_path=? WHERE invoice_no=?", (str(dest), no))
        con.execute("""UPDATE sales_invoices SET po=COALESCE(?, po), order_date=COALESCE(?, order_date),
                       invoice_date=COALESCE(?, invoice_date), items_net=?, ship_net=?, net=?, vat=?, total=?, kind=?
                       WHERE invoice_no=?""",
                    (inv["po"], inv["order_date"], inv["invoice_date"], inv["items_net"], inv["ship_net"],
                     inv["net"], inv["vat"], inv["total"], inv["kind"], no))
        con.execute("DELETE FROM sales_lines WHERE invoice_no=?", (no,))
        for i, ln in enumerate(lines, 1):
            con.execute("""INSERT INTO sales_lines (invoice_no, line_no, description, qty, unit_net, vat_rate,
                           unit_gross, amount_gross) VALUES (?,?,?,?,?,?,?,?)""",
                        (no, i, ln["description"], ln["qty"], ln["unit_net"], ln["vat_rate"], ln["unit_gross"],
                         ln["amount_gross"]))
        n += 1
    con.commit()
    return n


def last_dates(con=None):
    """Latest invoice date per store, to choose the range to request next."""
    from . import store
    con = con or store.db()
    ensure_schema(con)
    return {r[0]: r[1] for r in con.execute("SELECT store, MAX(invoice_date) FROM sales_invoices GROUP BY store")}

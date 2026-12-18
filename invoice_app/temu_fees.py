"""TEMU fee invoices (what TEMU charges us): service fees, shipping-label fees
and their credit notes, issued monthly by Whaleco Technology Limited.

Seller Center > Tax document library > Seller tax invoice lists them for the whole
business (all stores). "View Details" fetches the invoice as JSON from the page's
own API and then prints it; the daily Claude task captures that JSON in Chrome
(printing switched off) and saves it to Downloads as
temu-fees-<store>-<date>.json = {"invoices": [<detail result>, ...]}.

`import_downloads()` stores each new invoice and its per-PO lines (fee_invoices /
fee_lines), files a copy of the invoice under Facturas/TEMU Comisiones/<YYYY-MM>/
and moves the capture into data/. The store of each line is found from its PO."""
import json
import re
import shutil
from datetime import date, datetime
from pathlib import Path

from .config import DATA_DIR, INVOICE_DIR

FEES_DIR = INVOICE_DIR / "TEMU Comisiones"
JSON_DIR = DATA_DIR / "temu_fee_json"
GLOB = "temu-fees-*.json"
UNKNOWN = "Tienda desconocida"

SCHEMA = """
CREATE TABLE IF NOT EXISTS fee_invoices (
  invoice_no TEXT PRIMARY KEY, kind TEXT, description TEXT, invoice_date TEXT, biz_month TEXT,
  period_from TEXT, period_to TEXT, net REAL, vat REAL, total REAL, vat_rate REAL,
  reverse_charge INTEGER, supplier TEXT, supplier_vat TEXT, file_path TEXT, added_at TEXT);
CREATE TABLE IF NOT EXISTS fee_lines (
  invoice_no TEXT, line_no INTEGER, po TEXT, fee_date TEXT, store TEXT, qty REAL,
  net REAL, vat REAL, total REAL, original_invoice TEXT, synced INTEGER DEFAULT 0,
  PRIMARY KEY (invoice_no, line_no));
"""

KINDS = {"Service fee": "Comisión de servicio", "Credit for service fee": "Abono comisión de servicio",
         "Shipping label fee": "Etiqueta de envío", "Credit for shipping label fee": "Abono etiqueta de envío"}
MONTHS = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct",
                                      "nov", "dec"], 1)}


def ensure_schema(con):
    con.executescript(SCHEMA)


def _money(s):
    if s in (None, ""):
        return None
    if isinstance(s, (int, float)):
        return round(float(s), 2)
    s = re.sub(r"[^\d,.\-]", "", str(s))
    s = s.replace(".", "").replace(",", ".") if "," in s else s
    return round(float(s), 2) if s not in ("", "-") else None


def _date(s):
    """'Nov 3, 2026' -> '2026-11-03'."""
    m = re.match(r"\s*([A-Za-z]{3})[a-z]*\.?\s+(\d{1,2}),\s*(\d{4})", s or "")
    if m and m[1].lower() in MONTHS:
        return date(int(m[3]), MONTHS[m[1].lower()], int(m[2])).isoformat()
    return None


def _store_for_po(con, po):
    if not po:
        return None
    r = con.execute("SELECT store FROM temu_orders WHERE po=? AND store IS NOT NULL LIMIT 1", (po,)).fetchone() \
        or con.execute("SELECT store FROM sales_invoices WHERE po=? AND store!=? LIMIT 1", (po, UNKNOWN)).fetchone()
    return r[0] if r else None


def save_invoice(con, r):
    """Store one invoice (the API's detail 'result'). Returns its number if new."""
    no = r.get("invoice_number")
    if not no or con.execute("SELECT 1 FROM fee_invoices WHERE invoice_no=?", (no,)).fetchone():
        return None
    inv_date = _date(r.get("invoice_date"))
    month = (inv_date or datetime.now().date().isoformat())[:7]
    dest = FEES_DIR / month / f"{inv_date or 'sin-fecha'}_{no}.json"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(r, ensure_ascii=False, indent=1), "utf-8")
    desc = r.get("invoice_desc") or ""
    con.execute("""INSERT INTO fee_invoices (invoice_no, kind, description, invoice_date, biz_month, period_from,
                   period_to, net, vat, total, vat_rate, reverse_charge, supplier, supplier_vat, file_path, added_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (no, KINDS.get(desc, desc), desc, inv_date, r.get("biz_month"), _date(r.get("start_time")),
                 _date(r.get("end_time")), _money(r.get("amount")), _money(r.get("vat_amount")),
                 _money(r.get("total")), r.get("vat_rate"), 1 if r.get("is_reverse_charge") else 0,
                 r.get("supplier_name"), r.get("supplier_vat_number"), str(dest),
                 datetime.now().isoformat(timespec="seconds")))
    for i, it in enumerate(r.get("seller_invoice_detail_item_list") or [], 1):
        po = it.get("biz_sn")
        con.execute("""INSERT INTO fee_lines (invoice_no, line_no, po, fee_date, store, qty, net, vat, total,
                       original_invoice) VALUES (?,?,?,?,?,?,?,?,?,?)""",
                    (no, i, po, _date(it.get("biz_time")), _store_for_po(con, po) or UNKNOWN, it.get("quantity"),
                     _money(it.get("amount_excluding_vat")), _money(it.get("vat_amount")),
                     _money(it.get("total_amount")), it.get("original_invoice_number")))
    con.commit()
    return no


def fix_stores(con):
    for inv, ln, po in con.execute("SELECT invoice_no, line_no, po FROM fee_lines WHERE store=?", (UNKNOWN,)).fetchall():
        s = _store_for_po(con, po)
        if s:
            con.execute("UPDATE fee_lines SET store=? WHERE invoice_no=? AND line_no=?", (s, inv, ln))
    con.commit()


def import_file(con, path):
    path = Path(path)
    data = json.loads(path.read_text("utf-8"))
    new = [n for r in (data.get("invoices") or []) if (n := save_invoice(con, r))]
    JSON_DIR.mkdir(parents=True, exist_ok=True)
    shutil.move(str(path), JSON_DIR / f"{datetime.now():%Y%m%d_%H%M%S}_{path.name}")
    return new


def import_downloads(con=None):
    """Import every fee capture waiting in Downloads. Returns a summary."""
    from . import store
    con = con or store.db()
    ensure_schema(con)
    out = {"files": 0, "new_invoices": 0}
    for f in sorted((Path.home() / "Downloads").glob(GLOB)):
        out["new_invoices"] += len(import_file(con, f))
        out["files"] += 1
    fix_stores(con)
    out["unknown_store_lines"] = con.execute("SELECT COUNT(*) FROM fee_lines WHERE store=?", (UNKNOWN,)).fetchone()[0]
    return out

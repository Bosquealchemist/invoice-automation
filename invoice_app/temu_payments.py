"""TEMU payments reports (Finances > Reports repository > Payments reports, CSV), one per store:
ES-<Store>-Reports-<from>-<to>.csv in Downloads.

Every money movement of the seller account is listed there. Order payments and refunds are
already in the P&L through TEMU's buyer invoices / credit notes and the orders report, and
transfers are payouts, so only the other charges are taken: fulfillment fines ('Out of stock
deduction', 'Delayed fulfillment deduction', ...), advertising fees and anything else TEMU
deducts. They are stored like TEMU fee invoices (fee_invoices / fee_lines, kind 'Multa TEMU'
or 'Publicidad TEMU'), so they reach the 'Comisiones TEMU' tab and the P&L. Shipping labels
are left out: TEMU bills them on its monthly fee invoice, which is imported already.
The CSV holds ship city/state, so it is kept in data/temu_payments/ (never committed)."""
import csv
import re
import shutil
from datetime import datetime
from pathlib import Path

from .config import DATA_DIR

DIR = DATA_DIR / "temu_payments"
GLOB = "ES-*-Reports-*.csv"
SKIP = {"order payment", "refund", "transfer", "reserve amount", "released amount"}


def _money(v):
    v = (v or "").strip()
    if "," in v:
        v = v.replace(".", "").replace(",", ".")
    try:
        return float(v)
    except ValueError:
        return 0.0


def _date(v):
    m = re.match(r"([A-Za-z]+)\.? (\d{1,2}), (\d{4})", v or "")
    if not m:
        return None
    return datetime.strptime(f"{m[1][:3]} {m[2]} {m[3]}", "%b %d %Y").date().isoformat()


def _kind(tx_type):
    t = tx_type.lower()
    if "shipping label" in t:
        return None                       # billed on TEMU's monthly fee invoice
    if "advertis" in t:
        return "Publicidad TEMU"
    if "deduction" in t or "fine" in t or "penalt" in t or "compensation" in t:
        return "Multa TEMU"
    return "Otro cargo TEMU"


def import_file(con, path):
    """Store the charges of one payments report. Returns how many are new."""
    path = Path(path)
    m = re.match(r"ES-(.+?)-Reports-", path.name)
    store_name = m[1] if m else "Tienda desconocida"
    new = 0
    with open(path, encoding="utf-8-sig", newline="") as fh:
        for r in csv.DictReader(fh):
            tx = (r.get("Transaction type") or "").strip()
            if tx.lower() in SKIP:
                continue
            kind = _kind(tx)
            amount = _money(r.get("Total")) or _money(r.get("Others"))
            ref = (r.get("Related ID") or "").strip()
            if not kind or not amount or not ref:
                continue
            if con.execute("SELECT 1 FROM fee_invoices WHERE invoice_no=?", (ref,)).fetchone():
                continue
            d = _date(r.get("Date/time"))
            net = round(-amount, 2)           # a deduction (-5,00) is a cost of 5,00; a reversal is negative
            po = (r.get("Order ID") or "").strip() or None
            con.execute("""INSERT INTO fee_invoices (invoice_no, kind, description, invoice_date, biz_month,
                           period_from, period_to, net, vat, total, vat_rate, reverse_charge, supplier,
                           supplier_vat, file_path, added_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                        (ref, kind, tx, d, (d or "")[:7], d, d, net, 0.0, net, 0, 0, "Temu (deducción en pagos)",
                         None, f"data/temu_payments/{path.name}", datetime.now().isoformat(timespec="seconds")))
            con.execute("""INSERT INTO fee_lines (invoice_no, line_no, po, fee_date, store, qty, net, vat, total,
                           original_invoice) VALUES (?,?,?,?,?,?,?,?,?,?)""",
                        (ref, 1, po if po and po.startswith("PO-") else None, d, store_name, 1, net, 0.0, net, None))
            new += 1
    con.commit()
    return new


def import_downloads(con=None):
    """Import every payments report waiting in Downloads (moved into data/temu_payments/).
    Reports already moved there are re-read too; known charges are skipped."""
    from . import store
    from .temu_fees import ensure_schema
    con = con or store.db()
    ensure_schema(con)
    DIR.mkdir(parents=True, exist_ok=True)
    for f in sorted((Path.home() / "Downloads").glob(GLOB)):
        shutil.move(str(f), DIR / f.name)
    out = {"files": 0, "new_charges": 0}
    for f in sorted(DIR.glob(GLOB)):
        out["new_charges"] += import_file(con, f)
        out["files"] += 1
    return out

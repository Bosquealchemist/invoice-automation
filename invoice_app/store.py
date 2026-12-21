"""SQLite store: remembers which invoices are already downloaded, their lines,
the TEMU orders seen, and which rows still have to go to the Google Sheet."""
import json
import sqlite3
from datetime import datetime

from .config import DB_PATH, SHEET_QUEUE

SCHEMA = """
CREATE TABLE IF NOT EXISTS invoices (
  supplier TEXT, invoice_no TEXT, invoice_date TEXT, order_ref TEXT,
  net REAL, vat REAL, total REAL, file_path TEXT, source_url TEXT,
  downloaded_at TEXT, synced INTEGER DEFAULT 0, extra TEXT,
  PRIMARY KEY (supplier, invoice_no));
CREATE TABLE IF NOT EXISTS lines (
  supplier TEXT, invoice_no TEXT, line_no INTEGER, sku TEXT, brand TEXT,
  description TEXT, qty REAL, unit_price REAL, amount REAL,
  temu_po TEXT, temu_store TEXT,
  PRIMARY KEY (supplier, invoice_no, line_no));
CREATE TABLE IF NOT EXISTS temu_orders (
  po TEXT, item_id TEXT, store TEXT, order_date TEXT, contribution_sku TEXT,
  supplier TEXT, supplier_sku TEXT, title TEXT, qty REAL, status TEXT,
  buyer TEXT, postcode TEXT, city TEXT,
  PRIMARY KEY (po, item_id));
"""


def db():
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA)
    cols = [r[1] for r in con.execute("PRAGMA table_info(invoices)")]
    if "po_synced" not in cols:
        con.execute("ALTER TABLE invoices ADD COLUMN po_synced TEXT")
    # sale amounts from the TEMU orders report (tax excl.), for sales not yet invoiced by TEMU
    tcols = [r[1] for r in con.execute("PRAGMA table_info(temu_orders)")]
    for col in ("item_status TEXT", "items_net REAL", "ship_net REAL", "tax REAL", "refund REAL", "base_net REAL"):
        if col.split()[0] not in tcols:
            con.execute(f"ALTER TABLE temu_orders ADD COLUMN {col}")
    from . import temu_fees, temu_sales
    temu_sales.ensure_schema(con)
    temu_fees.ensure_schema(con)
    return con


def has_invoice(con, supplier, invoice_no):
    return con.execute("SELECT 1 FROM invoices WHERE supplier=? AND invoice_no=?",
                       (supplier, invoice_no)).fetchone() is not None


def save_invoice(con, inv: dict, lines: list[dict]):
    # upsert that keeps 'synced' / 'po_synced', so re-parsing never re-sends rows
    con.execute("""INSERT INTO invoices
        (supplier, invoice_no, invoice_date, order_ref, net, vat, total, file_path,
         source_url, downloaded_at, synced, extra)
        VALUES (?,?,?,?,?,?,?,?,?,?,0,?)
        ON CONFLICT(supplier, invoice_no) DO UPDATE SET invoice_date=excluded.invoice_date,
          order_ref=excluded.order_ref, net=excluded.net, vat=excluded.vat, total=excluded.total,
          file_path=excluded.file_path, source_url=excluded.source_url, extra=excluded.extra""",
                (inv["supplier"], inv["invoice_no"], inv.get("invoice_date"), inv.get("order_ref"),
                 inv.get("net"), inv.get("vat"), inv.get("total"), inv.get("file_path"),
                 inv.get("source_url"), datetime.now().isoformat(timespec="seconds"),
                 json.dumps(inv.get("extra") or {}, ensure_ascii=False)))
    con.execute("DELETE FROM lines WHERE supplier=? AND invoice_no=?", (inv["supplier"], inv["invoice_no"]))
    from .common import guess_brand
    from .parsers import known_brands
    for i, ln in enumerate(lines or [{}], 1):
        if not ln.get("brand") and ln.get("sku") != "PORTES":
            ln["brand"] = guess_brand(ln.get("description"), known_brands())
        con.execute("""INSERT INTO lines (supplier, invoice_no, line_no, sku, brand, description,
            qty, unit_price, amount) VALUES (?,?,?,?,?,?,?,?,?)""",
                    (inv["supplier"], inv["invoice_no"], i, ln.get("sku"), ln.get("brand"),
                     ln.get("description"), ln.get("qty"), ln.get("unit_price"), ln.get("amount")))
    con.commit()


# ---------------------------------------------------------------- Google Sheet sync
# The sheet is append-only. Rows are sent as `appendCells` requests with typed
# values (no text->number/date guessing). TEMU POs live in a 'TEMU' tab
# (one row per invoice match); the 'TEMU PO' columns of Facturas/Líneas are a
# single XLOOKUP array formula in the header, so they stay right even when the
# user sorts or filters, and a PO found days later needs no row edit.
SHEET_IDS = {"Facturas": 0, "Líneas": 1, "TEMU": 2, "Ventas TEMU": 3, "Ventas líneas": 4, "Comisiones TEMU": 6}


def _cell(v, kind=None):
    if v is None or v == "":
        return {}
    if kind == "date":
        from datetime import date as _d
        try:
            serial = (_d.fromisoformat(str(v)[:10]) - _d(1899, 12, 30)).days
            return {"userEnteredValue": {"numberValue": serial}}
        except ValueError:
            return {"userEnteredValue": {"stringValue": str(v)}}
    if kind == "num" and isinstance(v, (int, float)):
        return {"userEnteredValue": {"numberValue": v}}
    return {"userEnteredValue": {"stringValue": str(v)}}


def _row(vals, kinds):
    return {"values": [_cell(v, k) for v, k in zip(vals, kinds)]}


INV_KINDS = [None, None, "date", None, "num", "num", "num", "skip", None, None, None]
LINE_KINDS = [None, None, "date", "num", None, None, None, "num", "num", "num", "skip", "skip"]
TEMU_KINDS = [None, None, None, None, "date", None]


def _append(sheet, rows):
    return {"appendCells": {"sheetId": SHEET_IDS[sheet], "rows": rows, "fields": "userEnteredValue"}}


def _txt(v):
    """Text that Sheets must not turn into a number/date (refs, postcodes, EANs)."""
    return None if v in (None, "") else "'" + str(v)


def _rel(path):
    from .config import INVOICE_DIR
    try:
        return str(__import__("pathlib").Path(path).relative_to(INVOICE_DIR)).replace("\\", "/")
    except Exception:
        return path


def build_sheet_queue(con, chunk=100):
    """Rows still to append, per tab, as plain value arrays for the Sheets
    append_values tool. null = leave the cell alone (the TEMU PO columns are
    filled by the header array formula)."""
    inv_rows, line_rows, temu_rows = [], [], []
    for r in con.execute("SELECT * FROM invoices WHERE synced=0 ORDER BY invoice_date, supplier, invoice_no"):
        extra = json.loads(r["extra"] or "{}")
        inv_rows.append([r["supplier"], _txt(r["invoice_no"]), r["invoice_date"], _txt(r["order_ref"]),
                         r["net"], r["vat"], r["total"], None, _txt(extra.get("cp")),
                         _rel(r["file_path"]), r["downloaded_at"][:16].replace("T", " ")])
    for r in con.execute("""SELECT l.*, i.invoice_date FROM lines l JOIN invoices i USING (supplier, invoice_no)
                            WHERE i.synced=0 AND (l.description IS NOT NULL OR l.amount IS NOT NULL)
                            ORDER BY i.invoice_date, l.supplier, l.invoice_no, l.line_no"""):
        line_rows.append([r["supplier"], _txt(r["invoice_no"]), r["invoice_date"], r["line_no"], _txt(r["sku"]),
                          r["brand"], r["description"], r["qty"], r["unit_price"], r["amount"]])
    for r in con.execute("""SELECT i.supplier, i.invoice_no, l.temu_po, l.temu_store, t.order_date
                            FROM invoices i JOIN lines l USING (supplier, invoice_no)
                            LEFT JOIN temu_orders t ON t.po = l.temu_po
                            WHERE l.line_no = 1 AND l.temu_po IS NOT NULL
                              AND l.temu_po IS NOT IFNULL(i.po_synced, '')
                            GROUP BY i.supplier, i.invoice_no"""):
        temu_rows.append([r["supplier"], _txt(r["invoice_no"]), r["temu_po"], r["temu_store"], r["order_date"],
                          datetime.now().strftime("%Y-%m-%d %H:%M")])
    # TEMU sales (buyer tax invoices). Held back while the store is unknown.
    sale_rows, sale_line_rows = [], []
    for r in con.execute("""SELECT * FROM sales_invoices WHERE synced=0 AND store!='Tienda desconocida'
                            ORDER BY invoice_date, store, invoice_no"""):
        sale_rows.append([r["store"], r["invoice_no"], r["po"], r["order_date"], r["invoice_date"],
                          r["items_net"], r["ship_net"], r["net"], r["vat"], r["total"],
                          _rel(r["file_path"]), r["added_at"][:16].replace("T", " ")])
    for r in con.execute("""SELECT l.*, s.store, s.invoice_date, s.po FROM sales_lines l
                            JOIN sales_invoices s USING (invoice_no)
                            WHERE s.synced=0 AND s.store!='Tienda desconocida'
                            ORDER BY s.invoice_date, s.store, l.invoice_no, l.line_no"""):
        desc = r["description"] or ""
        desc = desc if len(desc) <= 140 else desc[:137].rsplit(" ", 1)[0] + "…"
        sale_line_rows.append([r["store"], r["invoice_no"], r["invoice_date"], r["line_no"], desc,
                               r["qty"], r["unit_net"], r["vat_rate"] / 100 if r["vat_rate"] is not None else None,
                               r["amount_gross"], r["po"]])
    # TEMU fee invoices, one row per charge (PO). Held back while the store is unknown.
    fee_rows = []
    for r in con.execute("""SELECT l.*, f.kind, f.biz_month, f.invoice_date, f.reverse_charge, f.file_path
                            FROM fee_lines l JOIN fee_invoices f USING (invoice_no)
                            WHERE l.synced=0 AND l.store!='Tienda desconocida'
                            ORDER BY l.fee_date, l.store, l.invoice_no, l.line_no"""):
        fee_rows.append([r["store"], r["invoice_no"], r["kind"], _txt(r["biz_month"]), r["invoice_date"], r["po"],
                         r["fee_date"], r["net"], r["vat"], r["total"], "Sí" if r["reverse_charge"] else "No",
                         _rel(r["file_path"])])
    batches = []
    for sheet, rows in (("Facturas", inv_rows), ("Líneas", line_rows), ("TEMU", temu_rows),
                        ("Ventas TEMU", sale_rows), ("Ventas líneas", sale_line_rows), ("Comisiones TEMU", fee_rows)):
        for i in range(0, len(rows), chunk):
            batches.append({"range": f"'{sheet}'!A1", "values": rows[i:i + chunk]})
    return batches, len(inv_rows), len(line_rows), len(temu_rows)


def write_sheet_queue(con, full=False):
    """Write data/sheet_queue.json: batches the Claude daily task sends with
    Google Sheets update_spreadsheet, then confirms with `mark-synced`."""
    from .config import SPREADSHEET_ID
    if full:
        con.execute("UPDATE invoices SET synced=0, po_synced=NULL")
        con.commit()
    batches, ni, nl, nt = build_sheet_queue(con)
    SHEET_QUEUE.write_text(json.dumps({
        "spreadsheetId": SPREADSHEET_ID, "created": datetime.now().isoformat(timespec="seconds"),
        "new_invoices": ni, "new_lines": nl, "new_temu_matches": nt, "batches": batches,
    }, ensure_ascii=False), encoding="utf-8")
    for i, b in enumerate(batches):   # one file per batch, easy to pass to the tool as-is
        (SHEET_QUEUE.parent / f"sheet_batch_{i:02d}.json").write_text(
            json.dumps(b, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    for old in SHEET_QUEUE.parent.glob("sheet_batch_*.json"):
        if int(old.stem.split("_")[-1]) >= len(batches):
            old.unlink()
    return ni


ORDERS_SNAPSHOT = SHEET_QUEUE.parent / "sheet_pedidos.json"


def write_orders_snapshot(con):
    """Every TEMU order (PO) with its sale amounts from the orders report, for the
    'Pedidos TEMU' tab. Unlike the other tabs it is rewritten in full every run
    (clear A2:J, then write), because orders change: cancelled, refunded, invoiced.
    Columns A-J: store, PO, order date, status, base, VAT, total, estimated TEMU commission
    not yet billed, its estimated charge date, estimated supplier cost (unshipped orders
    without supplier invoice, dated on the order date). Column K is a formula (TEMU sales invoice).
    The P&L counts a PO's sale from its TEMU buyer invoice when there is one, and
    from this tab (by order date) while there is none.
    Base = items after discounts + shipping, tax excl., less refunds; cancelled items count 0."""
    from datetime import date, timedelta
    # TEMU commission per item = sale price after discounts - base price paid to the seller
    # (matches TEMU's service-fee invoices). It is charged when the order ships, ~2-6 days after
    # the order, and billed around the 3rd of the next month. Until then it is estimated here:
    # only for POs without a fee invoice line, dated order date + 4 days but never inside a
    # month TEMU has already billed. Shipping-label fees cannot be estimated (0).
    commission = """SELECT {} FROM fee_lines l JOIN fee_invoices f USING (invoice_no)
                    WHERE f.kind NOT IN ('Multa TEMU', 'Publicidad TEMU', 'Otro cargo TEMU')"""
    billed = {r[0] for r in con.execute(commission.format("DISTINCT l.po") + " AND l.po IS NOT NULL")}
    last = con.execute(commission.format("MAX(l.fee_date)")).fetchone()[0]
    first_open = date.fromisoformat(last[:10]) + timedelta(days=1) if last else None
    pos = {}
    for r in con.execute("""SELECT * FROM temu_orders WHERE items_net IS NOT NULL AND order_date IS NOT NULL
                            ORDER BY store, order_date, po"""):
        p = pos.setdefault(r["po"], {"store": r["store"], "d": r["order_date"], "st": r["status"],
                                     "net": 0.0, "vat": 0.0, "fee": 0.0})
        p["d"] = min(p["d"], r["order_date"])
        if str(r["item_status"] or r["status"] or "").lower().startswith("cancel"):
            continue
        items, ship, refund = r["items_net"] or 0, r["ship_net"] or 0, r["refund"] or 0
        kept = max(0.0, 1 - refund / (items + ship)) if items + ship > 0 else 0.0
        p["net"] += items + ship - refund
        p["vat"] += (r["tax"] or 0) * kept
        if r["base_net"] is not None and items > 0:
            p["fee"] += max(0.0, items - r["base_net"]) * max(0.0, 1 - refund / items)
    # Supplier cost of orders not yet shipped (so not yet invoiced by the dropshipper):
    # sale x the store's real cost/sale ratio, from POs that have both a sale and a matched
    # supplier invoice. Shipped orders without a matched invoice are left out: their invoice is
    # usually already in the purchases, just not matched, and would be counted twice.
    costed = {r[0] for r in con.execute("SELECT DISTINCT temu_po FROM lines WHERE temu_po IS NOT NULL")}
    cost_po = {}
    for r in con.execute("""SELECT l.temu_po po, SUM(i.net) c FROM lines l JOIN invoices i USING (supplier, invoice_no)
                            WHERE l.line_no = 1 AND l.temu_po IS NOT NULL GROUP BY l.temu_po"""):
        cost_po[r["po"]] = r["c"] or 0
    sums = {}
    for po, p in pos.items():
        if po in cost_po and p["net"] > 0:
            s = sums.setdefault(p["store"], [0.0, 0.0])
            s[0] += cost_po[po]
            s[1] += p["net"]
    ratio = {st: c / v for st, (c, v) in sums.items() if v > 0}
    all_c, all_v = sum(s[0] for s in sums.values()), sum(s[1] for s in sums.values())
    rows = []
    for po, p in pos.items():
        net, vat = round(max(p["net"], 0), 2), round(p["vat"], 2)
        fee, fee_date = None, None
        if po not in billed and p["fee"] > 0:
            fd = date.fromisoformat(p["d"]) + timedelta(days=4)
            if first_open and fd < first_open:
                fd = first_open
            fee, fee_date = round(p["fee"], 2), fd.isoformat()
        cost = None
        if po not in costed and net > 0 and str(p["st"]).lower() == "unshipped":
            r = ratio.get(p["store"], all_c / all_v if all_v else 0)
            cost = round(net * r, 2)
        rows.append([p["store"], po, p["d"], p["st"], net, vat, round(net + vat, 2), fee, fee_date, cost])
    ORDERS_SNAPSHOT.write_text(json.dumps({"range": "'Pedidos TEMU'!A2", "clear": "'Pedidos TEMU'!A2:J",
                                           "values": rows}, ensure_ascii=False, separators=(",", ":")),
                               encoding="utf-8")
    return len(rows)


def mark_synced(con):
    """Call after every batch of sheet_queue.json was written to the Sheet."""
    con.execute("UPDATE invoices SET synced=1 WHERE synced=0")
    con.execute("UPDATE sales_invoices SET synced=1 WHERE synced=0 AND store!='Tienda desconocida'")
    con.execute("UPDATE fee_lines SET synced=1 WHERE synced=0 AND store!='Tienda desconocida'")
    con.execute("""UPDATE invoices SET po_synced = (SELECT temu_po FROM lines l WHERE l.supplier=invoices.supplier
                   AND l.invoice_no=invoices.invoice_no AND l.line_no=1)""")
    con.commit()
    for f in SHEET_QUEUE.parent.glob("sheet_batch_*.json"):
        f.unlink()
    SHEET_QUEUE.unlink(missing_ok=True)


def status():
    con = db()
    for r in con.execute("SELECT supplier, COUNT(*) n, MIN(invoice_date) a, MAX(invoice_date) b, "
                         "SUM(total) t, SUM(synced=0) pending FROM invoices GROUP BY supplier"):
        print(dict(r))
    print("lines:", con.execute("SELECT COUNT(*), SUM(temu_po IS NOT NULL) FROM lines").fetchone()[:])
    print("temu orders:", con.execute("SELECT COUNT(*) FROM temu_orders").fetchone()[0])
    for r in con.execute("SELECT store, COUNT(*) n, MIN(invoice_date) a, MAX(invoice_date) b, SUM(net) base, "
                         "SUM(net IS NULL) unreadable, SUM(synced=0) pending FROM sales_invoices GROUP BY store"):
        print("ventas", dict(r))
    for r in con.execute("SELECT l.store, f.kind, COUNT(*) n, SUM(l.net) base, SUM(l.synced=0) pending "
                         "FROM fee_lines l JOIN fee_invoices f USING (invoice_no) GROUP BY l.store, f.kind"):
        print("comisiones", dict(r))

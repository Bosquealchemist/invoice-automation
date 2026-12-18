"""TEMU Seller Center: export the 'All orders' report (CSV) and match every
supplier invoice to the TEMU PO it fulfilled.

Matching (per invoice):
  1. same supplier (TEMU 'Contribution SKU' prefix, e.g. ENGEL-, BTS-)
  2. same delivery postcode
  3. supplier order placed 0-6 days after the TEMU order
  4. tie-break: buyer name similarity, then closest date
The report holds customer data, so the CSV stays in data/ (never committed)."""
import csv
import io
import json
import re
import unicodedata
from datetime import date, datetime, timedelta
from difflib import SequenceMatcher

from . import store
from .config import DATA_DIR, TEMU_SKU_PREFIX

REPORT_URL = "https://seller-eu.temu.com/order-reports.html"


def _norm(s):
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9 ]", " ", s).strip()


def _col(header, *names):
    h = [_norm(x) for x in header]
    for n in names:
        for i, x in enumerate(h):
            if n in x:
                return i
    return None


def _parse_date(s):
    s = (s or "").strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d", "%d/%m/%Y %H:%M:%S", "%d/%m/%Y",
                "%b %d, %Y, %I:%M %p", "%m/%d/%Y %H:%M"):
        try:
            return datetime.strptime(s[:len(fmt) + 6].split(" CET")[0].split(" CEST")[0], fmt).date().isoformat()
        except ValueError:
            continue
    m = re.search(r"(\d{4})-(\d{2})-(\d{2})", s)
    return m[0] if m else None


def load_report(con, text):
    """Store the rows of an exported TEMU CSV report."""
    rows = list(csv.reader(io.StringIO(text.lstrip("\ufeff"))))
    if not rows:
        return 0
    hd = rows[0]
    c = {k: _col(hd, *v) for k, v in {
        "po": ("order id", "parent order", "po"),
        "item": ("order item id", "sub order", "item id"),
        "sku": ("contribution sku", "sku contribution", "seller sku", "contribution"),
        "title": ("product name", "goods name", "product title"),
        "qty": ("quantity", "qty"),
        "date": ("purchase date", "order time", "order date", "created"),
        "status": ("order status", "status"),
        "buyer": ("recipient name", "consignee", "buyer name", "recipient", "full name"),
        "postcode": ("post code", "postal code", "postcode", "zip"),
        "city": ("city",),
        "store": ("store", "site", "country"),
    }.items()}
    n = 0
    for r in rows[1:]:
        g = lambda k: (r[c[k]].strip() if c[k] is not None and c[k] < len(r) else "")
        po = g("po")
        if not po:
            continue
        sku = g("sku")
        pref, _, rest = sku.partition("-")
        supplier = TEMU_SKU_PREFIX.get(pref.upper())
        con.execute("""INSERT OR REPLACE INTO temu_orders (po, item_id, store, order_date, contribution_sku,
            supplier, supplier_sku, title, qty, status, buyer, postcode, city)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (po, g("item") or sku, g("store"), _parse_date(g("date")), sku, supplier,
                     rest if supplier else sku, g("title")[:300], float(g("qty") or 0) or None,
                     g("status"), g("buyer"), re.sub(r"\D", "", g("postcode"))[:5], g("city")))
        n += 1
    con.commit()
    return n


def match(con):
    """Fill lines.temu_po for invoices whose order can be tied to a TEMU PO."""
    temu = [dict(r) for r in con.execute("SELECT * FROM temu_orders")]
    by_cp = {}
    for t in temu:
        by_cp.setdefault(t["postcode"], []).append(t)
    matched = 0
    for inv in con.execute("SELECT * FROM invoices"):
        extra = json.loads(inv["extra"] or "{}")
        cp = re.sub(r"\D", "", str(extra.get("cp") or ""))[:5]
        if not cp:
            continue
        odate = extra.get("pedido_fecha") or inv["invoice_date"]
        if not odate:
            continue
        od = date.fromisoformat(odate)
        best, score = None, -1
        for t in by_cp.get(cp, []):
            if t["supplier"] and t["supplier"] != inv["supplier"]:
                continue
            if not t["order_date"]:
                continue
            gap = (od - date.fromisoformat(t["order_date"])).days
            if gap < -1 or gap > 6:
                continue
            s = SequenceMatcher(None, _norm(extra.get("cliente")), _norm(t["buyer"])).ratio() * 2 - abs(gap) * 0.1
            s += 1 if t["supplier"] == inv["supplier"] else 0
            if s > score:
                best, score = t, s
        if best:
            con.execute("UPDATE lines SET temu_po=?, temu_store=? WHERE supplier=? AND invoice_no=?",
                        (best["po"], best["store"], inv["supplier"], inv["invoice_no"]))
            matched += 1
    con.commit()
    return matched


def _download_report(ctx, full):
    """Request an 'All orders' CSV in Order reports, wait for it and return its text."""
    page = ctx.new_page()
    page.goto(REPORT_URL, timeout=90000)
    if "login" in page.url:
        raise RuntimeError("TEMU: not logged in")
    page.wait_for_timeout(4000)
    for label in ("OK", "Got it", "Close"):
        b = page.get_by_role("button", name=re.compile(label, re.I))
        if b.count():
            try:
                b.first.click(timeout=3000)
            except Exception:
                pass
    page.get_by_text("All orders", exact=True).click()
    page.get_by_text("CSV", exact=True).click()
    # 'Month' covers the current month; for the backfill use the custom range picker
    if full:
        page.get_by_text("Custom date range", exact=True).click()
        start = (date.today() - timedelta(days=170)).strftime("%Y-%m-%d")
        inp = page.get_by_placeholder(re.compile("Start date"))
        inp.click()
        inp.fill(f"{start} ~ {date.today():%Y-%m-%d}")
        page.keyboard.press("Enter")
    else:
        page.get_by_text("Month", exact=True).click()
    page.get_by_role("button", name=re.compile("Request report")).click()
    for _ in range(40):              # up to ~10 minutes
        page.wait_for_timeout(15000)
        page.reload()
        page.wait_for_timeout(4000)
        first = page.locator("tbody tr").first
        if first.get_by_text("Download", exact=True).count():
            with page.expect_download(timeout=120000) as dl:
                first.get_by_text("Download", exact=True).click()
            path = DATA_DIR / f"temu_report_{datetime.now():%Y%m%d_%H%M}.csv"
            dl.value.save_as(path)
            page.close()
            return path
    page.close()
    raise RuntimeError("TEMU report not ready after 10 minutes")


def sync_temu_ctx(ctx, con, full=False):
    path = _download_report(ctx, full)
    raw = path.read_bytes()
    if raw[:2] == b"PK":   # zipped
        import zipfile
        z = zipfile.ZipFile(io.BytesIO(raw))
        text = "\n".join(z.read(n).decode("utf-8-sig") for n in z.namelist() if n.endswith(".csv"))
    else:
        text = raw.decode("utf-8-sig", errors="replace")
    n = load_report(con, text)
    m = match(con)
    return {"ok": True, "temu_rows": n, "invoices_matched": m, "report": path.name}


def sync_temu(full=False):
    from .browser import open_context
    con = store.db()
    with open_context(headless=True) as ctx:
        print(sync_temu_ctx(ctx, con, full))
    store.write_sheet_queue(con)

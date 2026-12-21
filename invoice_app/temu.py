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
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 ]", " ", s)).strip()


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
    if m:
        return m[0]
    # "Dec 17, 2026, 11:51 pm CET(UTC+1)" - parsed by hand (locale-independent)
    m = re.match(r"([A-Za-z]{3})[a-z]*\.? (\d{1,2}), (\d{4})", s)
    months = "jan feb mar apr may jun jul aug sep oct nov dec".split()
    if m and m[1].lower() in months:
        return date(int(m[3]), months.index(m[1].lower()) + 1, int(m[2])).isoformat()
    return None


def load_report(con, text, store_name=""):
    """Store the rows of an exported TEMU CSV report. The report has no store
    column (one report per store account), so the store name is passed in."""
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
        "store": ("store name", "shop name"),
        "item_status": ("order item status",),
        # amounts, tax excl.: items after discounts + shipping = base of TEMU's buyer invoice
        "items_net": ("retail price total after discounts",),
        "ship_net": ("shipping total",),
        "ptax": ("product tax",),
        "stax": ("shipping tax",),
        "refund": ("product refund",),
        # what TEMU pays the seller; items_net - base_net = TEMU's commission (checked on the Nov invoices)
        "base_net": ("base price total after discount", "base price total"),
    }.items()}

    def money(v):
        v = re.sub(r"[^\d,.\-]", "", v or "")
        if "," in v and "." in v:
            v = v.replace(".", "").replace(",", ".") if v.rfind(",") > v.rfind(".") else v.replace(",", "")
        try:
            return float(v.replace(",", "."))
        except ValueError:
            return None
    n = 0
    for r in rows[1:]:
        g = lambda k: (r[c[k]].strip() if c[k] is not None and c[k] < len(r) else "")
        po = g("po")
        if not po:
            continue
        sku = g("sku")
        pref, _, rest = sku.partition("-")
        supplier = TEMU_SKU_PREFIX.get(pref.upper())
        has_amounts = c["items_net"] is not None
        tax = (money(g("ptax")) or 0) + (money(g("stax")) or 0) if has_amounts else None
        con.execute("""INSERT OR REPLACE INTO temu_orders (po, item_id, store, order_date, contribution_sku,
            supplier, supplier_sku, title, qty, status, buyer, postcode, city,
            item_status, items_net, ship_net, tax, refund, base_net)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (po, g("item") or sku, g("store") or store_name,_parse_date(g("date")), sku, supplier,
                     rest if supplier else sku, g("title")[:300], float(g("qty") or 0) or None,
                     g("status"), g("buyer"), re.sub(r"\D", "", g("postcode"))[:5], g("city"),
                     g("item_status") or None,
                     money(g("items_net")) if has_amounts else None,
                     money(g("ship_net")) if has_amounts else None, tax,
                     money(g("refund")) if has_amounts else None,
                     money(g("base_net")) if c["base_net"] is not None else None))
        n += 1
    con.commit()
    return n


def match(con):
    """Fill lines.temu_po for invoices whose order can be tied to a TEMU PO."""
    temu = [dict(r) for r in con.execute("SELECT * FROM temu_orders")]
    by_cp, by_code = {}, {}
    for t in temu:
        by_cp.setdefault(t["postcode"], []).append(t)
        if t["supplier"] and t["supplier_sku"]:
            by_code.setdefault((t["supplier"], t["supplier_sku"].upper()), []).append(t)
    # Score every plausible (invoice, TEMU order item) pair, then assign greedily,
    # best score first, so each TEMU item backs at most one supplier invoice.
    # temu_orders keeps every report ever imported, so a full recompute is safe.
    pairs = []
    invoices = [dict(r) for r in con.execute("SELECT * FROM invoices")]
    for inv in invoices:
        extra = json.loads(inv["extra"] or "{}")
        cp = re.sub(r"\D", "", str(extra.get("cp") or ""))[:5]
        odate = extra.get("pedido_fecha") or inv["invoice_date"]
        if not odate or (inv["total"] or 0) < 0:   # credit notes never back an order
            continue
        # OCR'd invoices (PRODAC) also carry every postcode on the page (cps) and the
        # code-like tokens of their product rows (refs), for when cp is missing or misread.
        cps = {c for c in extra.get("cps") or [] if c}
        refs = {r.upper() for r in extra.get("refs") or []}
        cands = {}                            # (po, item) -> (temu row, bonus)
        def add(t, bonus):
            k = (t["po"], t["item_id"])
            if bonus > cands.get(k, (None, -1))[1]:
                cands[k] = (t, bonus)
        for t in by_cp.get(cp, []) if cp else []:
            add(t, 0)
        if cps or refs:
            for c in cps:
                for t in by_cp.get(c, []):
                    if t["supplier"] == inv["supplier"]:
                        add(t, 1.0)
            for r in refs:
                for t in by_code.get((inv["supplier"], r), []):
                    add(t, 2.0)
            # one misread digit in an OCR'd postcode (e.g. 20433 for 20493): weakest clue
            for c in cps:
                for pc, ts in by_cp.items():
                    if pc and len(pc) == 5 and pc != c and sum(a != b for a, b in zip(pc, c)) == 1:
                        for t in ts:
                            if t["supplier"] == inv["supplier"]:
                                add(t, 0.3)
        if not cands:
            continue
        od = date.fromisoformat(odate)
        for t, bonus in cands.values():
            if t["supplier"] and t["supplier"] != inv["supplier"]:
                continue
            if not t["order_date"] or (t["status"] or "").lower().startswith("cancel"):
                continue
            gap = (od - date.fromisoformat(t["order_date"])).days
            if gap < -1 or gap > 6:
                continue
            s = SequenceMatcher(None, _norm(extra.get("cliente")), _norm(t["buyer"])).ratio() * 2
            s += 1 if t["supplier"] == inv["supplier"] else 0
            s += bonus
            s -= abs(gap - 1) * 0.2          # supplier orders usually go out the day after
            pairs.append((s, (inv["supplier"], inv["invoice_no"]), (t["po"], t["item_id"]), t))
    pairs.sort(key=lambda p: -p[0])
    used_inv, used_item, matched = set(), set(), 0
    con.execute("UPDATE lines SET temu_po=NULL, temu_store=NULL")
    for s, ik, tk, t in pairs:
        if ik in used_inv or tk in used_item:
            continue
        used_inv.add(ik)
        used_item.add(tk)
        con.execute("UPDATE lines SET temu_po=?, temu_store=? WHERE supplier=? AND invoice_no=?",
                    (t["po"], t["store"], ik[0], ik[1]))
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


def import_file(path, store_name="Bussola Brands"):
    """Load a report saved by hand (or from the browser pane) and match it.
    The file is moved into data/ so customer data never sits in Facturas/ or Downloads."""
    import shutil
    from pathlib import Path
    src = Path(path)
    dest = src if src.parent == DATA_DIR else DATA_DIR / f"temu_{_norm(store_name).replace(' ', '_')}_{src.name}"
    if dest != src:
        shutil.move(str(src), dest)
    raw = dest.read_bytes()
    if raw[:2] == b"PK":
        import zipfile
        z = zipfile.ZipFile(io.BytesIO(raw))
        text = "\n".join(z.read(n).decode("utf-8-sig") for n in z.namelist() if n.endswith(".csv"))
    else:
        text = raw.decode("utf-8-sig", errors="replace")
    con = store.db()
    n = load_report(con, text, store_name)
    m = match(con)
    store.write_sheet_queue(con)
    return {"temu_rows": n, "invoices_matched": m, "file": dest.name}


STORES = ("Bussola Brands", "Love Boutique", "PuraVita Casa", "Spazio Sublime", "Vita Luminea")


def import_downloads():
    """Import every TEMU order report waiting in the user's Downloads folder.
    Store = a store name found in the file name (rename the file to add it),
    otherwise Bussola Brands."""
    from pathlib import Path
    done = []
    for f in sorted((Path.home() / "Downloads").glob("order_export*.csv")):
        low = _norm(f.stem.replace("_", " ").replace("-", " "))
        store_name = next((s for s in STORES if _norm(s) in low), "Bussola Brands")
        done.append(import_file(f, store_name))
    return done


def sync_temu(full=False):
    from .browser import open_context
    con = store.db()
    with open_context(headless=True) as ctx:
        print(sync_temu_ctx(ctx, con, full))
    store.write_sheet_queue(con)

"""One scraper per dropshipper. Each `collect(ctx, con, full)` downloads invoices
that are not yet in the database and returns how many it saved.

full=False (daily): stop paging once a page has only known invoices.
full=True  (backfill): walk the whole history."""
import json
import re
from datetime import date, timedelta

from . import store
from .common import num, iso_date, invoice_path, download, pdf_text
from .parsers import parse_lines


def _log(*a):
    print(*a, flush=True)


def _cells(page, row_selector="table tr"):
    """Return the table as a list of {header: (text, [hrefs])}."""
    return page.evaluate("""(sel) => {
        const rows = [...document.querySelectorAll(sel)];
        if (!rows.length) return [];
        const head = [...rows[0].querySelectorAll('th,td')].map(c => c.innerText.trim().toUpperCase());
        return rows.slice(1).map(r => {
            const o = {};
            [...r.querySelectorAll('td')].forEach((c, i) => {
                o[head[i] || ('C' + i)] = [c.innerText.trim(),
                    [...c.querySelectorAll('a')].map(a => a.href)];
            });
            o._attrs = [...r.querySelectorAll('[data-id]')].map(e => e.getAttribute('data-id'));
            return o;
        });
    }""", row_selector)


def _get(row, *keys):
    for k in keys:
        for h, v in row.items():
            if h != "_attrs" and k in h:
                return v
    return ("", [])


def _finish(ctx, con, supplier, inv, url, ext=".pdf", lines=None):
    dest = invoice_path(supplier, inv.get("invoice_date"), inv["invoice_no"], ext)
    if not dest.exists() and not download(ctx, url, dest):
        _log(f"  [{supplier}] could not download {inv['invoice_no']}")
        return False
    inv["file_path"] = str(dest)
    inv["source_url"] = url.split("&crt=")[0] if "dreamlove" in url else url
    text = pdf_text(dest) if ext == ".pdf" else ""
    parsed = parse_lines(supplier, text)
    for k in ("net", "vat", "total", "invoice_date", "order_ref"):
        if inv.get(k) in (None, "") and parsed["header"].get(k) not in (None, ""):
            inv[k] = parsed["header"][k]
    inv.setdefault("extra", {})
    for k in ("cp", "freight"):
        if parsed["header"].get(k) and not inv["extra"].get(k):
            inv["extra"][k] = parsed["header"][k]
    store.save_invoice(con, inv, lines if lines else parsed["lines"])
    _log(f"  [{supplier}] {inv['invoice_no']} {inv.get('invoice_date')} total={inv.get('total')} "
         f"lines={len(lines or parsed['lines'])}")
    return True


# ---------------------------------------------------------------- Dreamlove
class _DreamloveOrders:
    """Order list (mis_pedidos), read page by page only as far as needed.
    The invoice has only our own address; the order PDF has the delivery address."""

    def __init__(self, ctx):
        self.ctx, self.page, self.n, self.done, self.orders = ctx, ctx.new_page(), 0, False, {}

    def _next_page(self):
        self.n += 1
        url = "https://store.dreamlove.es/mp-1-50-mis_pedidos/" if self.n == 1 else \
            f"https://store.dreamlove.es/mp-1-50-mis_pedidos-{self.n}/"
        self.page.goto(url, timeout=90000)
        rows = [r for r in _cells(self.page) if _get(r, "NUMERAC")[0]]
        if not rows:
            self.done = True
        for r in rows:
            no, links = _get(r, "NUMERAC")
            pdf = next((h for h in links if "/presups/" in h), None)
            self.orders[no.strip()] = {"fecha": iso_date(_get(r, "FECHA")[0]), "pdf": pdf}

    def info(self, order_no):
        """{'pedido_fecha', 'cp'} for an order, or {} if it is not found."""
        order_no = (order_no or "").strip()
        if not order_no:
            return {}
        while order_no not in self.orders and not self.done and self.n < 200:
            self._next_page()
        o = self.orders.get(order_no)
        if not o:
            return {}
        out = {"pedido_fecha": o["fecha"]}
        if o["pdf"]:
            try:
                r = self.ctx.request.get(o["pdf"], timeout=90000)
                if r.status == 200 and r.body()[:4] == b"%PDF":
                    import tempfile, os
                    fd, tmp = tempfile.mkstemp(suffix=".pdf")
                    os.close(fd)
                    with open(tmp, "wb") as f:
                        f.write(r.body())
                    text = pdf_text(tmp)
                    os.unlink(tmp)
                    m = re.search(r"DIRECCI[ÓO]N ENTREGA[^\n]*?(?<![\d.,])(\d{5})(?![\d.,])", text, re.I)
                    if m:
                        out["cp"] = m[1]
            except Exception as e:
                _log(f"  [Dreamlove] order {order_no}: {e}")
        return out

    def close(self):
        self.page.close()


def dreamlove(ctx, con, full):
    page = ctx.new_page()
    orders = _DreamloveOrders(ctx)
    saved, n = 0, 1
    while True:
        url = "https://store.dreamlove.es/mf-1-50-mis_facturas/" if n == 1 else \
            f"https://store.dreamlove.es/mf-1-50-mis_facturas-{n}/"
        page.goto(url, timeout=90000)
        if "acceso" in page.url:
            from .credentials import dreamlove_login
            dreamlove_login(page)
            page.goto(url, timeout=90000)
            if "acceso" in page.url:
                raise RuntimeError("Dreamlove: login failed")
        rows = [r for r in _cells(page) if _get(r, "NUMERAC")[1]]
        if not rows:
            break
        new = 0
        for r in rows:
            no, links = _get(r, "NUMERAC")
            if store.has_invoice(con, "Dreamlove", no):
                continue
            inv = {"supplier": "Dreamlove", "invoice_no": no,
                   "invoice_date": iso_date(_get(r, "FECHA")[0]),
                   "order_ref": _get(r, "PEDIDO")[0],
                   "net": num(_get(r, "BASE")[0]), "vat": num(_get(r, "IVA")[0]),
                   "total": num(_get(r, "IMPORTE")[0]),
                   "extra": {"estado": _get(r, "ESTADO")[0]}}
            inv["extra"].update(orders.info(inv["order_ref"]))
            if _finish(ctx, con, "Dreamlove", inv, links[0]):
                saved += 1; new += 1
        if not new and not full:
            break
        n += 1
    orders.close()
    page.close()
    return saved


# ---------------------------------------------------------------- Lovecherry
def lovecherry(ctx, con, full):
    page = ctx.new_page()
    page.goto("https://www.lovecherry.es/gb/module/customerattachment/default", timeout=90000)
    if "log-in" in page.url or "login" in page.url:
        raise RuntimeError("Lovecherry: not logged in")
    saved = 0
    for r in _cells(page):
        fname, links = _get(r, "FILENAME")
        if not links:
            continue
        stem = re.sub(r"\.pdf$", "", fname, flags=re.I)
        m = re.search(r"(\d{4})_(\d{2})_LC_(\d+)", stem)
        no = f"{m[1]}/{m[2]}/LC/{m[3]}" if m else stem
        if store.has_invoice(con, "Lovecherry", no):
            continue
        inv = {"supplier": "Lovecherry", "invoice_no": no,
               "invoice_date": iso_date(_get(r, "DATE")[0]), "extra": {"filename": fname}}
        if _finish(ctx, con, "Lovecherry", inv, links[0]):
            saved += 1
    page.close()
    return saved


# ---------------------------------------------------------------- BTS
def bts(ctx, con, full):
    page = ctx.new_page()
    saved = 0
    for kind, path in (("factura", "myorderinvoices"), ("abono", "mycreditinvoices")):
        n = 1
        while True:
            page.goto(f"https://www.btswholesaler.com/es/area/{path}?page={n}", timeout=90000)
            if "nologin" in page.url or page.locator("input[type=password]:visible").count():
                raise RuntimeError("BTS: not logged in")
            rows = [r for r in _cells(page) if _get(r, "FACTURA")[0]]
            if not rows:
                break
            new = 0
            for r in rows:
                no = _get(r, "NÚMERO DE FACTURA", "NUMERO DE FACTURA", "FACTURA")[0]
                links = [h for h in sum((v[1] for k, v in r.items() if k != "_attrs"), []) if "invoice" in h or "credit" in h]
                if not no or not links or store.has_invoice(con, "BTS", no):
                    continue
                inv = {"supplier": "BTS", "invoice_no": no,
                       "invoice_date": iso_date(_get(r, "FECHA")[0]),
                       "order_ref": _get(r, "PEDIDO")[0],
                       "total": num(_get(r, "IMPORTE")[0]), "extra": {"tipo": kind}}
                if _finish(ctx, con, "BTS", inv, links[0]):
                    saved += 1; new += 1
            # stop when the site ignores ?page= (same first row again) or nothing new
            first = rows[0].get(next(iter(rows[0])))[0]
            if (not new and not full) or getattr(bts, "_last", None) == (path, first):
                break
            bts._last = (path, first)
            n += 1
    page.close()
    return saved


# ---------------------------------------------------------------- Nova Engel
def novaengel(ctx, con, full):
    page = ctx.new_page()
    page.goto("https://drop.novaengel.com/es/Pedido/Estado", timeout=90000)
    page.wait_for_load_state("networkidle", timeout=90000)
    page.wait_for_selector("#form0", timeout=60000)
    if not page.locator("#form0").count():
        raise RuntimeError("Nova Engel: not logged in")
    start = date(2020, 1, 1) if full else date.today() - timedelta(days=45)
    # The search form stores the date filter in the server session; the grid pages
    # (Estado?page=N&rows=100) then list the orders of that filter.
    page.request.post("https://drop.novaengel.com/es/Pedido/FiltraPedido", form={
        "pedidodesde": start.strftime("%d/%m/%Y"), "pedidohasta": date.today().strftime("%d/%m/%Y"),
        "facturadesde": "", "facturahasta": "", "referencia": ""}, timeout=180000)
    saved, seen_pages, pg = 0, set(), 1
    while pg < 200:
        page.goto(f"https://drop.novaengel.com/es/Pedido/Estado?page={pg}&rows=100", timeout=180000)
        page.wait_for_load_state("networkidle", timeout=120000)
        rows = [r for r in _cells(page, "#my-ajax-grid tr") if _get(r, "Nº PEDIDO")[0]]
        key = tuple(_get(r, "Nº PEDIDO")[0] for r in rows[:3])
        if not rows or key in seen_pages:
            break
        seen_pages.add(key)
        _log(f"  [NovaEngel] page {pg}: {len(rows)} orders")
        for r in rows:
            inv_no = _get(r, "NºFACTURA", "NºFACTURA")[0]
            links = _get(r, "FACTURA")[1] or [h for h in sum((v[1] for k, v in r.items() if k != "_attrs"), []) if "getinvoice" in h]
            links = [h for h in links if "getinvoice" in h]
            if not inv_no or not links or store.has_invoice(con, "NovaEngel", inv_no):
                continue
            pid = (r.get("_attrs") or [None])[0]
            lines = []
            if pid:
                resp = ctx.request.get(f"https://drop.novaengel.com/Web/Pedido/Lineas?pedidoId={pid}", timeout=60000)
                try:
                    for ln in resp.json():
                        lines.append({"sku": ln.get("EAN"), "description": ln.get("Descripcion"),
                                      "qty": ln.get("Unidades"), "unit_price": ln.get("Precio"),
                                      "amount": ln.get("Total")})
                except Exception:
                    pass
            total = num(_get(r, "TOTAL FACTURA")[0])
            vat = num(_get(r, "TOTAL IMPUESTOS")[0])
            inv = {"supplier": "NovaEngel", "invoice_no": inv_no,
                   "invoice_date": iso_date(_get(r, "FECHA FACTURA")[0]) or iso_date(_get(r, "FECHA")[0]),
                   "order_ref": _get(r, "Nº PEDIDO")[0], "total": total, "vat": vat,
                   "net": round(total - vat, 2) if total is not None and vat is not None else None,
                   "extra": {"estado": _get(r, "ESTADO")[0], "portes": _get(r, "PORTES")[0],
                             "cliente": _get(r, "NOMBRE")[0], "cp": _get(r, "CP")[0],
                             "pedido_fecha": iso_date(_get(r, "FECHA")[0])}}
            if _finish(ctx, con, "NovaEngel", inv, links[0], lines=lines):
                saved += 1
        if len(rows) < 100:
            break
        pg += 1
    page.close()
    return saved


def refresh_brands(ctx):
    """Save the brand names offered in the BTS brand filter to data/brands.json
    (used to tell the brand apart from the product name)."""
    import json
    from .config import DATA_DIR
    page = ctx.new_page()
    try:
        page.goto("https://www.btswholesaler.com/es/area/orders", timeout=90000)
        page.wait_for_load_state("domcontentloaded")
        names = page.evaluate("""() => [...document.querySelectorAll('select option')]
            .map(o => o.textContent.replace(/\\(\\d+\\)\\s*$/, '').trim())
            .filter(t => t && !/^Seleccione/i.test(t))""")
    finally:
        page.close()
    f = DATA_DIR / "brands.json"
    old = json.loads(f.read_text(encoding="utf-8")) if f.exists() else []
    allb = sorted(set(old) | {n for n in names if 1 < len(n) < 40})
    f.write_text(json.dumps(allb, ensure_ascii=False, indent=0), encoding="utf-8")
    return len(allb)


ALL = {"NovaEngel": novaengel, "BTS": bts, "Lovecherry": lovecherry, "Dreamlove": dreamlove}

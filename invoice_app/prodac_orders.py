"""PRODAC order spreadsheets, e-mailed with each batch of orders:

  pedidos-bussola-DDMMYY.xlsx              one row per PRODAC order (W number): date, amount,
                                           delivery contact and delivery postcode ('Entrega CP')
  seguimiento-pedidos-bussola-DDMMYY.xlsx  GLS shipments: 'referencia' = PRODAC invoice number
                                           without its leading 0, recipient ('destinatario'), town

Joined, they give each PRODAC invoice its delivery postcode and recipient, which the
scanned invoice often does not show legibly. The files hold customer data, so they are
kept in data/prodac/ (never committed) and nothing from them goes to the Sheet except
the postcode already shown for every invoice."""
import re
import unicodedata
from datetime import date, datetime, timedelta
from difflib import SequenceMatcher

from .config import DATA_DIR

DIR = DATA_DIR / "prodac"


def _norm(s):
    s = unicodedata.normalize("NFKD", str(s or "")).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


def _day(v):
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", str(v or ""))
    return date(int(m[1]), int(m[2]), int(m[3])) if m else None


def _cp(v):
    d = re.sub(r"\D", "", str(v or "").split(".")[0])
    return d.zfill(5) if 4 <= len(d) <= 5 else None


def save_attachment(filename, payload):
    """Keep a spreadsheet from a PRODAC mail. Returns True if it is new."""
    if not re.search(r"pedidos.*\.xlsx$", filename or "", re.I):
        return False
    DIR.mkdir(parents=True, exist_ok=True)
    dest = DIR / re.sub(r"[^\w.\-]", "_", filename)
    if dest.exists() and dest.read_bytes() == payload:
        return False
    if dest.exists():   # same name, different content: keep both
        dest = dest.with_name(f"{dest.stem}_{datetime.now():%Y%m%d%H%M%S}{dest.suffix}")
    dest.write_bytes(payload)
    return True


def _keyed(sheets):
    """Header-keyed rows of the first sheet (list of row tuples) that has a header row."""
    for rows in sheets:
        head, out = None, []
        for r in rows:
            if head is None:
                if r and any(_norm(c) in ("referencia", "entrega cp") for c in r):
                    head = [_norm(c) for c in r]
                continue
            if any(c not in (None, "") for c in r):
                out.append(dict(zip(head, r)))
        if head:
            return head, out
    return None, []


def _strict_sheets(path):
    """Fallback for 'Strict Open XML' files, which openpyxl opens with no sheets:
    read the sheet XML directly (cell text only; date serials become dates)."""
    import zipfile
    import xml.etree.ElementTree as ET
    z = zipfile.ZipFile(path)
    tag = lambda e: e.tag.rsplit("}", 1)[-1]
    shared = []
    if "xl/sharedStrings.xml" in z.namelist():
        for si in ET.fromstring(z.read("xl/sharedStrings.xml")):
            shared.append("".join(t.text or "" for t in si.iter() if tag(t) == "t"))
    sheets = []
    for name in sorted(n for n in z.namelist() if re.match(r"xl/worksheets/sheet\d+\.xml$", n)):
        rows = []
        for row in (e for e in ET.fromstring(z.read(name)).iter() if tag(e) == "row"):
            cells = {}
            for c in (e for e in row if tag(e) == "c"):
                col = re.match(r"[A-Z]+", c.get("r", "A"))[0]
                idx = 0
                for ch in col:
                    idx = idx * 26 + ord(ch) - 64
                v = next((e for e in c.iter() if tag(e) in ("v", "t")), None)
                val = v.text if v is not None else None
                if c.get("t") == "s" and val is not None:
                    val = shared[int(val)]
                cells[idx - 1] = val
            rows.append(tuple(cells.get(i) for i in range(max(cells) + 1)) if cells else ())
        sheets.append(rows)
    # date columns hold Excel serials here
    for rows in sheets:
        for i, r in enumerate(rows):
            if i and r:
                rows[i] = tuple((date(1899, 12, 30) + timedelta(days=float(c))).isoformat()
                                if j == 2 and c and re.fullmatch(r"\d{5}(\.\d+)?", str(c)) else c
                                for j, c in enumerate(r))
    return sheets


def _rows(path):
    import warnings
    import openpyxl
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        head, out = _keyed(ws.iter_rows(values_only=True) for ws in wb.worksheets)
    finally:
        wb.close()
    return (head, out) if head else _keyed(_strict_sheets(path))


def load():
    """Read every saved spreadsheet: (orders, shipments)."""
    orders, ships = [], []
    for f in sorted(DIR.glob("*.xlsx")) if DIR.exists() else []:
        try:
            head, rows = _rows(f)
        except Exception as e:
            print(f"  [PRODAC] cannot read {f.name}: {e}")
            continue
        if not head:
            continue
        if "entrega cp" in head:
            for r in rows:
                cp = _cp(r.get("entrega cp"))
                if cp:
                    orders.append({"order": f"{r.get('serie') or ''}{r.get('numero') or ''}", "date": _day(r.get("fecha")),
                                   "amount": r.get("importe total"), "name": _norm(r.get("entrega contacto")),
                                   "town": _norm(r.get("entrega poblacion")), "cp": cp})
        elif "referencia" in head:
            for r in rows:
                ref = re.sub(r"\D", "", str(r.get("referencia") or ""))
                if ref:
                    ships.append({"invoice": ref.zfill(7), "date": _day(r.get("fecha")),
                                  "name": _norm(r.get("destinatario")), "town": _norm(r.get("localidad"))})
    return orders, ships


def _amount(v):
    try:
        return round(float(str(v).replace(",", ".")), 2)
    except (TypeError, ValueError):
        return None


def apply(con):
    """Give PRODAC invoices the delivery postcode and recipient from the spreadsheets.
    1. shipment row with the invoice number -> recipient -> order row with that recipient -> CP
    2. otherwise: a single order row with the invoice total, placed 0-4 days before the invoice.
    The OCR'd postcode is kept as cp_ocr. Returns how many invoices got data."""
    import json
    orders, ships = load()
    if not orders and not ships:
        return 0
    ship_by_inv = {s["invoice"]: s for s in ships}
    invs = [dict(r) for r in con.execute("SELECT * FROM invoices WHERE supplier='PRODAC'")]
    # 1. via the shipment list. A customer may order several times, so every (invoice, order)
    #    pair is scored and each PRODAC order goes to one invoice only, best score first:
    #    same recipient, same town, same amount, order placed shortly before the shipment.
    pairs = []
    for i, inv in enumerate(invs):
        s = ship_by_inv.get(re.sub(r"\D", "", inv["invoice_no"]).zfill(7)) \
            if not inv["invoice_no"][:1].isalpha() else None
        inv["_ship"] = s
        if not s:
            continue
        for j, o in enumerate(orders):
            days = (s["date"] - o["date"]).days if o["date"] and s["date"] else 3
            if not 0 <= days <= 10:
                continue
            name = SequenceMatcher(None, s["name"], o["name"]).ratio()
            if name < 0.8:
                continue
            sc = name + (0.2 if s["town"] == o["town"] else 0) - days * 0.03
            if inv["total"] is not None and _amount(o["amount"]) == round(inv["total"], 2):
                sc += 0.5
            pairs.append((sc, i, j))
    found, used = {}, set()
    for sc, i, j in sorted(pairs, reverse=True):
        if i not in found and j not in used:
            found[i] = (orders[j], "seguimiento")
            used.add(j)
    # 2. otherwise: the only unused order with the invoice total, placed 0-4 days before it
    for i, inv in enumerate(invs):
        idate = _day(inv["invoice_date"])
        if i in found or inv["total"] is None or not idate:
            continue
        same = [j for j, o in enumerate(orders) if j not in used and _amount(o["amount"]) == round(inv["total"], 2)
                and o["date"] and 0 <= (idate - o["date"]).days <= 4]
        if len(same) == 1:
            found[i] = (orders[same[0]], "importe")
            used.add(same[0])
    n = 0
    for i, inv in enumerate(invs):
        extra = json.loads(inv["extra"] or "{}")
        if i not in found:
            if extra.pop("cp_source", None):   # undo a link from an earlier pass
                for k in ("pedido", "pedido_fecha", "cliente"):
                    extra.pop(k, None)
                if "cp_ocr" in extra:
                    extra["cp"] = extra.pop("cp_ocr")
            if inv["_ship"]:   # recipient known even without a postcode
                extra["cliente"] = inv["_ship"]["name"]
            con.execute("UPDATE invoices SET extra=? WHERE supplier=? AND invoice_no=?",
                        (json.dumps(extra, ensure_ascii=False), inv["supplier"], inv["invoice_no"]))
            continue
        o, how = found[i]
        if extra.get("cp") and extra.get("cp") != o["cp"] and "cp_ocr" not in extra:
            extra["cp_ocr"] = extra["cp"]
        extra.update({"cp": o["cp"], "cliente": o["name"], "pedido": o["order"],
                      "pedido_fecha": o["date"].isoformat() if o["date"] else None, "cp_source": how})
        con.execute("UPDATE invoices SET extra=? WHERE supplier=? AND invoice_no=?",
                    (json.dumps(extra, ensure_ascii=False), inv["supplier"], inv["invoice_no"]))
        n += 1
    con.commit()
    return n

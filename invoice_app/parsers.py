"""Extract header totals, delivery postcode and product lines from invoice PDF text.
Each supplier has its own layout (tuned on real invoices). Anything that cannot
be read is left empty rather than guessed."""
import re
import unicodedata

from .common import num, iso_date, guess_brand

MONEY = r"-?\d{1,3}(?:\.\d{3})*,\d{2}|-?\d+\.\d{2}|-?\d+,\d{2}"

def _own_postcode():
    """Our own billing postcode (never a delivery address). Kept out of Git in data/local.json."""
    import json
    from .config import DATA_DIR
    try:
        return json.loads((DATA_DIR / "local.json").read_text("utf-8")).get("own_postcode", "")
    except Exception:
        return ""


OWN_POSTCODE = _own_postcode()


def _find(text, *patterns, flags=re.I | re.M):
    for p in patterns:
        m = re.search(p, text, flags)
        if m:
            return m.group(1)
    return None


_BRANDS = None


def known_brands():
    """Brand names collected from the suppliers' brand filters (data/brands.json)."""
    global _BRANDS
    if _BRANDS is None:
        import json
        from .config import DATA_DIR
        f = DATA_DIR / "brands.json"
        _BRANDS = json.loads(f.read_text(encoding="utf-8")) if f.exists() else []
    return _BRANDS


def _plain(s):
    return unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower()


def _repeated_brand(desc):
    """BTS writes '<Brand> <Brand product name>': 'Don Algodón Don Algodon Edt' -> 'Don Algodón'."""
    w = desc.split()
    for k in range(min(4, len(w) // 2), 0, -1):
        if _plain(" ".join(w[:k])) == _plain(" ".join(w[k:2 * k])):
            return " ".join(w[:k]), " ".join(w[k:])
    return None, desc


# ------------------------------------------------------------------ BTS
def bts(text):
    h = {
        "invoice_no": _find(text, r"^(LC-[A-Z]+-[A-Z0-9]+)$"),
        "invoice_date": iso_date(_find(text, r"Date:\s*(\d{2}/\d{2}/\d{4})")),
        "order_ref": _find(text, r"Order:\s*(\S+)"),
        "net": num(_find(text, rf"^Subtotal\s+({MONEY})")),
        "vat": num(_find(text, rf"^Taxes[^\n]*?\s({MONEY})€?\s*$")),
        "total": num(_find(text, rf"^Total\s+({MONEY})")),
    }
    lines_txt = text.splitlines()
    try:
        start = next(i for i, l in enumerate(lines_txt) if l.startswith("Product reference"))
    except StopIteration:
        return h, []
    # Layout: '<name part 1>' / '#EAN qty Unit price€ total€' / '<name part 2>'
    out, buf = [], []

    def flush_tail(next_is_product):
        # lines between two products: first one ends the previous name, the rest start the next
        nonlocal buf
        prev = out[-1] if out and "_desc" in out[-1] else None
        if prev is not None and buf:
            take = 1 if next_is_product and len(buf) >= 2 else (0 if next_is_product else len(buf))
            prev["_desc"].extend(buf[:take])
            buf = buf[take:]

    for l in lines_txt[start + 1:]:
        if re.match(r"^(Subtotal|Total)\b", l):
            break
        m = re.match(rf"^#?(\d{{8,14}}|\S+)\s+(\d+)\s+Units?\s+({MONEY})€\s+({MONEY})€", l)
        s = re.match(rf"^Shipping\s+(.*?)\s+({MONEY})€\s+({MONEY})€", l)
        if m:
            flush_tail(True)
            out.append({"sku": m[1].lstrip("#"), "qty": num(m[2]), "unit_price": num(m[3]),
                        "amount": num(m[4]), "_desc": buf})
            buf = []
        elif s:
            flush_tail(False)
            out.append({"sku": "PORTES", "description": f"Portes {s[1]}", "brand": None,
                        "qty": 1, "unit_price": num(s[2]), "amount": num(s[3])})
        else:
            buf.append(l)
    flush_tail(False)
    for ln in out:
        if "_desc" in ln:
            desc = " ".join(ln.pop("_desc")).strip()
            brand, rest = _repeated_brand(desc)
            ln["description"] = desc
            ln["brand"] = brand or guess_brand(desc, known_brands())
    h["cp"] = _postcode(text, exclude={"18220"})
    return h, out


# ------------------------------------------------------------------ Lovecherry
def lovecherry(text):
    m = re.search(r"^LC (\d+) (\d{2}/\d{2}/\d{2})", text, re.M)
    h = {"invoice_date": None, "order_ref": None}
    if m:
        d, mth, y = m[2].split("/")
        h["invoice_date"] = f"20{y}-{mth}-{d}"
    h["order_ref"] = _find(text, r"Pedido n[ºo°]\s*(LC\s*-\s*\d+)")
    if h["order_ref"]:
        h["order_ref"] = h["order_ref"].replace(" ", "")
    # Block after 'TOTAL BRUTO ...': one line per VAT rate ('... BASE %IVA CUOTA'),
    # then a line with only the invoice total.
    blk = re.search(r"TOTAL BRUTO[^\n]*\n((?:[\d.,\s-]+\n)+)", text)
    if blk:
        rows = [re.findall(MONEY, l) for l in blk[1].strip().splitlines() if l.strip()]
        if rows and len(rows[-1]) == 1:
            h["total"] = num(rows[-1][0])
            rows = rows[:-1]
        net = vat = 0.0
        for nums in rows:
            idx = max((i for i, x in enumerate(nums) if i > 0 and x in ("21,00", "10,00", "4,00", "5,00", "0,00")),
                      default=None)
            if idx is not None and idx + 1 < len(nums):
                net += num(nums[idx - 1]); vat += num(nums[idx + 1])
        if rows:
            h["net"], h["vat"] = round(net, 2), round(vat, 2)
    out = []
    for l in text.splitlines():
        m = re.match(rf"^(?!P TRANSPORTE|PL KILOS)(\S+)\s+(.+?)\s+(\d+,\d{{2}})\s+({MONEY})\s+({MONEY})\s+({MONEY})\s+(\d+,\d{{2}})$", l)
        m2 = re.match(rf"^(?!P TRANSPORTE|PL KILOS)(\S+)\s+(.+?)\s+(\d+,\d{{2}})\s+({MONEY})\s+({MONEY})\s+(\d+,\d{{2}})$", l)
        t = re.match(rf"^P TRANSPORTE\s+(.+?)\s+(\d+,\d{{2}})\s+({MONEY})\s+({MONEY})", l)
        if m:
            out.append({"sku": m[1], "description": m[2], "qty": num(m[3]), "unit_price": num(m[4]),
                        "amount": num(m[6])})
        elif m2:
            out.append({"sku": m2[1], "description": m2[2], "qty": num(m2[3]), "unit_price": num(m2[4]),
                        "amount": num(m2[5])})
        elif t:
            out.append({"sku": "PORTES", "description": f"Portes {t[1]}", "qty": num(t[2]),
                        "unit_price": num(t[3]), "amount": num(t[4])})
        elif out and l.startswith("BARCODE:") and out[-1]["sku"] != "PORTES":
            ean = l.split(":", 1)[1].strip()
            if ean:
                out[-1]["ean"] = ean
    for ln in out:
        if ln["sku"] != "PORTES":
            ln["brand"] = guess_brand(ln["description"]) or ln["description"].split()[0]
            if ln.get("ean"):
                ln["sku"] = f"{ln['sku']} / {ln.pop('ean')}"
    h["cp"] = _postcode(text, exclude={"03360"})
    return h, out


# ------------------------------------------------------------------ Nova Engel (lines come from the site API)
def novaengel(text):
    h = {
        "invoice_date": iso_date(_find(text, r"^EN\d+\s+\S+\s+\S+\s+(\d{2}/\d{2}/\d{4})")),
    }
    m = re.search(rf"^({MONEY}|\d+\.\d\d)\s+({MONEY}|\d+\.\d\d)\s+({MONEY}|\d+\.\d\d)\s+({MONEY}|\d+\.\d\d)\s+({MONEY}|\d+\.\d\d)\s+({MONEY}|\d+\.\d\d)$",
                  text, re.M)
    if m:
        h["net"], h["vat"], h["total"] = num(m[4]), num(m[5]), num(m[6])
        h["freight"] = num(m[3])
    return h, []


# ------------------------------------------------------------------ Dreamlove / generic
LINE = re.compile(rf"^(?P<sku>[A-Z0-9][\w\-./]{{3,}})\s+(?P<desc>.+?)\s+(?P<qty>-?\d+(?:,\d+)?)\s+"
                  rf"(?P<price>{MONEY})(?:\s+[\d,.%]+)*?\s+(?P<amount>{MONEY})\s*€?$")


def generic(text):
    h = {
        "invoice_date": iso_date(_find(text, r"Fecha[^\n\d]{0,20}(\d{1,2}/\d{1,2}/\d{4})")),
        "net": num(_find(text, rf"Base imponible[^\d\-\n]*({MONEY})")),
        "total": num(_find(text, rf"^Total[^\d\-\n]*({MONEY})\s*€?\s*$")),
    }
    out = []
    for raw in text.splitlines():
        m = LINE.match(raw.strip())
        if not m:
            continue
        desc = m["desc"].strip()
        if re.search(r"total|base|iva|subtotal", desc, re.I) and len(desc) < 25:
            continue
        out.append({"sku": m["sku"], "description": desc, "brand": guess_brand(desc),
                    "qty": num(m["qty"]), "unit_price": num(m["price"]), "amount": num(m["amount"])})
    h["cp"] = _postcode(text, exclude=set())
    return h, out


def _postcode(text, exclude):
    for cp in re.findall(r"(?<![\d.,])(\d{5})(?![\d.,])", text):
        if cp != OWN_POSTCODE and cp not in exclude and not cp.startswith("0000"):
            return cp
    return None


# ------------------------------------------------------------------ Dreamlove
# The description is on its own line(s); the next line carries
# "D-229246 8435565912659 1 €2,95 21.00 % €3,57" (code, EAN, qty, net price, VAT, gross).
DL_LINE = re.compile(r"^(?P<sku>[A-Z0-9][\w\-./]*(?: [A-Z0-9][\w\-./]*)*?)\s+(?:HS/INTRASTAT:\S+\s+)?(?:(?P<ean>\d{8,14})\s+)?(?P<qty>-?\d+)\s+"
                     r"€\s?(?P<price>-?[\d.]*\d,\d\d)\s+[\d.]+\s*%\s+€\s?(?P<gross>-?[\d.]*\d,\d\d)")
DL_FEE = re.compile(r"^(?:Dropshipping|Logistics:.*?|Portes.*?)\s+-?\d+\s+€\s?(?P<price>-?[\d.]*\d,\d\d)\s", re.I)
# Returns put code and description on one line: "1011 BLACK LEG AVENUE - MEDIAS ... 1 €-4,03 21.00 % €-4,88"
DL_INLINE = re.compile(r"^(?P<text>.+?)\s+(?P<qty>-?\d+)\s+€\s?(?P<price>-?[\d.]*\d,\d\d)\s+[\d.]+\s*%\s+€")
DL_SKIP = re.compile(r"^(HS/INTRASTAT|Nº LOTE|N° LOTE|PAÍS ORIGEN|C[óo]digo Producto)", re.I)


def dreamlove(text):
    h = {"total": num(_find(text, r"^Total:\s*€\s?(-?[\d.]*\d,\d\d)"))}
    m = re.search(r"Base Imponible\s+TOTAL IVA\s*\n\s*€\s?(-?[\d.]*\d,\d\d)\s+€\s?(-?[\d.]*\d,\d\d)\s+€\s?(-?[\d.]*\d,\d\d)",
                  text)
    if m:
        h["net"], h["vat"] = num(m[2]), num(m[3])
    out, desc, started, freight = [], [], False, 0.0
    for raw in text.splitlines():
        s = raw.strip()
        if s.startswith("Código Producto"):
            started, desc = True, []
            continue
        if not started or not s:
            continue
        if s.startswith("Tot AD") or s.startswith("Total:"):
            break
        f = DL_FEE.match(s)
        if f:
            freight += num(f["price"]) or 0
            desc = []
            continue
        mm = DL_LINE.match(s) if desc else None
        sku = mm["sku"] if mm else None
        if not mm:
            mm = DL_INLINE.match(s)
        if mm:
            d = " ".join(desc).strip() if sku else mm["text"].strip()
            # The € column before the VAT % is the net amount for the whole line.
            qty, amount = num(mm["qty"]), num(mm["price"])
            out.append({"sku": sku, "description": d, "brand": guess_brand(d), "qty": qty,
                        "unit_price": round(amount / qty, 4) if qty else amount, "amount": amount})
            desc = []
            continue
        if DL_SKIP.match(s):
            continue
        desc.append(s)
    if freight:
        h["freight"] = round(freight, 2)
    return h, out


# ------------------------------------------------------------------ PRODAC (scanned, read by OCR)
PRODAC_OWN = {"29196"}      # PRODAC's own postcode; ours is OWN_POSTCODE
OCR_DIGITS = str.maketrans("SsOoIlB", "5500118")
PD_LINE = re.compile(r"^(?P<code>[A-Z0-9][A-Z0-9\-]{3,})\s+(?P<desc>.+?)\s+(?P<qty>\d+,\d{2})\s+(?P<price>\d+,\d{2,3})\s+"
                     r"(?:21|10|4)\s+(?P<amount>\d+,\d{2})$")


def prodac(text):
    """OCR text is noisy, so only values that check out are kept:
    VAT rows must satisfy base x rate = VAT, product rows qty x price = amount."""
    h = {}
    m = re.search(r"^[oOcC]?\s*(\d{5,7})\s+(\d{1,2}/\d{1,2}/\d{4})", text, re.M)
    if m:
        h["invoice_date"] = iso_date(m[2])
    # 'C' series (e.g. C41216) = credit note (abono) cancelling an earlier invoice: amounts negative
    credit = bool(m and re.match(r"^[cC]\s*\d{5}\s", m[0]))     # invoices have 6-7 digits, credit notes 5
    net = vat = 0.0
    tail = text.split("Base Imponible", 1)[-1] if "Base Imponible" in text else ""
    for b, rate, v in re.findall(r"^-?\s?(\d+,\d{2})\s+(21|10|4)\s+-?\s?(\d+,\d{2})\b", tail, re.M):
        b, v = num(b), num(v)
        if abs(b * int(rate) / 100 - v) <= 0.02:
            net += b
            vat += v
    if net:
        sign = -1 if credit else 1
        h["net"], h["vat"], h["total"] = round(sign * net, 2), round(sign * vat, 2), round(sign * (net + vat), 2)
    if credit:
        h["credit_note"] = True
        r = re.search(r"FACTURA\s+0?(\d{6})", text)       # the invoice it cancels, e.g. 'FACTURA 4822801'
        if r:
            h["cancels"] = "0" + r[1]
    # Delivery block sits between the "Albarán" line and the product header-less rows.
    block = text.split("Albar", 1)[-1].split("Base Imponible", 1)[0]
    # Postcode = first 5-character token starting a line, after fixing OCR look-alikes.
    for line in block.splitlines()[1:]:
        tok = line.strip().split(" ", 1)[0]
        if len(tok) != 5 or sum(ch.isdigit() for ch in tok) < 3:
            continue
        cp = tok.translate(OCR_DIGITS)
        if cp.isdigit() and cp != OWN_POSTCODE and cp not in PRODAC_OWN and "01" <= cp[:2] <= "52":
            h["cp"] = cp
            break
    # Clues for the TEMU matcher when the postcode is missing or misread:
    # refs = code-like tokens of the product rows (PRODAC article codes, e.g. P500, 24100),
    # cps  = every plausible postcode anywhere on the page.
    inv_no = m[1] if m else ""
    skip = {OWN_POSTCODE, inv_no} | PRODAC_OWN
    refs = set()
    for tok in re.findall(r"[A-Z0-9][A-Z0-9\-]{2,11}", text.upper()):   # OCR may put codes outside the block
        fixed = tok.translate(OCR_DIGITS)
        if tok in skip or fixed in skip:
            continue
        if any(ch.isdigit() for ch in tok):
            refs.update({tok, fixed})
        elif any(ch.isdigit() for ch in fixed) and sum(ch.isalpha() for ch in fixed) <= 1:
            refs.add(fixed)                   # PSOO -> P500
    cps = set()
    for tok in re.findall(r"\b[0-9A-Za-z]{5}\b", text):
        cp = tok.translate(OCR_DIGITS)
        if (cp.isdigit() and sum(ch.isdigit() for ch in tok) >= 2 and "01" <= cp[:2] <= "52"   # 13SOO = 13500
                and cp not in skip):
            cps.add(cp)
    h["refs"], h["cps"] = sorted(refs)[:200], sorted(cps)
    out = []
    for raw in block.splitlines():
        mm = PD_LINE.match(raw.strip())
        if mm and abs(num(mm["qty"]) * num(mm["price"]) - num(mm["amount"])) <= 0.02:
            d = mm["desc"].strip(" -")
            out.append({"sku": mm["code"], "description": d, "brand": "PRODAC", "qty": num(mm["qty"]),
                        "unit_price": num(mm["price"]), "amount": num(mm["amount"])})
    return h, out


SUPPLIER_PARSERS = {"BTS": bts, "Lovecherry": lovecherry, "NovaEngel": novaengel, "Dreamlove": dreamlove,
                    "PRODAC": prodac}


def parse_lines(supplier, text):
    if not text:
        return {"header": {}, "lines": []}
    h, lines = SUPPLIER_PARSERS.get(supplier, generic)(text)
    return {"header": {k: v for k, v in h.items() if v not in (None, "")}, "lines": lines}

"""Invoices that arrive by e-mail (the company's invoices Gmail account), read over IMAP.

Uses a Gmail *app password* kept in Windows Credential Manager:
    python -m invoice_app set-password Gmail
(user = the Gmail address, password = the 16-letter app password from
 https://myaccount.google.com/apppasswords)

Every PDF attachment of a mail that looks like an invoice is saved to
Facturas/Email-<sender>/<YYYY-MM>/ and recorded like any other invoice."""
import email
import imaplib
import re
from datetime import date, timedelta
from email.header import decode_header, make_header
from email.utils import parseaddr, parsedate_to_datetime

from . import store
from .common import invoice_path, pdf_text, safe
from .credentials import get
from .parsers import parse_lines

KEYWORDS = ("factura", "invoice", "fra.", "fra ", "recibo", "receipt", "abono", "rechnung", "fattura")
SUPPLIER_DOMAINS = {"novaengel": "NovaEngel", "btswholesaler": "BTS", "lovecherry": "Lovecherry",
                    "dreamlove": "Dreamlove", "temu": "TEMU", "prodac": "PRODAC"}
# These suppliers' invoices are downloaded from their own websites, which number them
# differently (e.g. Lovecherry FALC2619170 by mail = 2026/01/LC/2619170 on the site),
# so their e-mailed copies are skipped instead of being recorded twice.
FROM_WEBSITE = {"NovaEngel", "BTS", "Lovecherry", "Dreamlove"}
# PDFs that arrive with invoice-like subjects but are not invoices.
NOT_INVOICE = re.compile(r"CONSEJO GENERAL DEL NOTARIADO|copia autorizada electr[óo]nica notarial", re.I)


def _dec(s):
    try:
        return str(make_header(decode_header(s or "")))
    except Exception:
        return s or ""


def _supplier_name(sender):
    name, addr = parseaddr(sender)
    dom = addr.split("@")[-1].lower()
    for k, v in SUPPLIER_DOMAINS.items():
        if k in dom:
            return v
    base = name or (dom.split(".")[-2] if "." in dom else dom)
    return "Email-" + safe(base)[:30]


def collect(con, full=False):
    user, pwd = get("Gmail")
    if not user:
        raise RuntimeError("Gmail: no app password saved (run: python -m invoice_app set-password Gmail)")
    M = imaplib.IMAP4_SSL("imap.gmail.com")
    M.login(user, pwd)
    M.select(_all_mail(M), readonly=True)
    since = date(2015, 1, 1) if full else date.today() - timedelta(days=7)
    # Gmail search syntax through IMAP
    q = f'has:attachment filename:pdf after:{since:%Y/%m/%d} -in:sent'
    typ, data = M.search(None, "X-GM-RAW", f'"{q}"')
    ids = data[0].split() if typ == "OK" else []
    saved = 0
    for mid in ids:
        typ, msg_data = M.fetch(mid, "(RFC822)")
        if typ != "OK":
            continue
        msg = email.message_from_bytes(msg_data[0][1])
        subject = _dec(msg.get("Subject"))
        sender = _dec(msg.get("From"))
        try:
            d = parsedate_to_datetime(msg.get("Date")).date().isoformat()
        except Exception:
            d = None
        for part in msg.walk():
            fn = _dec(part.get_filename())
            if not fn or not fn.lower().endswith(".pdf"):
                continue
            hay = (subject + " " + fn).lower()
            if not any(k in hay for k in KEYWORDS):
                continue
            supplier = _supplier_name(sender)
            if supplier in FROM_WEBSITE:
                continue
            inv_no = re.sub(r"\.pdf$", "", fn, flags=re.I)
            m = re.match(r"(?:factura|invoice|fra\.?)\s+([A-Z]?\s?\d[\w\-/]*)", inv_no, re.I)
            if m:                      # "Factura 0482430 PRODAC SL" -> "0482430"
                inv_no = m[1].replace(" ", "")
            key = f"{inv_no}"
            if store.has_invoice(con, supplier, key):
                continue
            dest = invoice_path(supplier, d, inv_no)
            dest.write_bytes(part.get_payload(decode=True))
            text = pdf_text(dest)
            if NOT_INVOICE.search(text[:4000]):     # e.g. a notarial deed attached to a mail about fees
                dest.unlink()
                continue
            parsed = parse_lines(supplier, text)
            h = parsed["header"]
            inv = {"supplier": supplier, "invoice_no": key, "invoice_date": h.get("invoice_date") or d,
                   "order_ref": h.get("order_ref"), "net": h.get("net"), "vat": h.get("vat"),
                   "total": h.get("total"), "file_path": str(dest),
                   "source_url": f"gmail:{_dec(msg.get('Message-ID'))}",
                   "extra": {"subject": subject, "from": sender, "cp": h.get("cp"),
                             **{k: h[k] for k in ("refs", "cps") if h.get(k)}}}
            store.save_invoice(con, inv, parsed["lines"])
            print(f"  [Gmail] {supplier} {key} {inv['invoice_date']} total={inv['total']}", flush=True)
            saved += 1
    # PRODAC order/shipment spreadsheets (delivery postcodes for the TEMU matcher)
    from .prodac_orders import save_attachment
    q = f'from:prodac.es filename:xlsx after:{since:%Y/%m/%d}'
    typ, data = M.search(None, "X-GM-RAW", f'"{q}"')
    for mid in data[0].split() if typ == "OK" else []:
        typ, msg_data = M.fetch(mid, "(RFC822)")
        if typ != "OK":
            continue
        for part in email.message_from_bytes(msg_data[0][1]).walk():
            fn = _dec(part.get_filename())
            if fn and fn.lower().endswith(".xlsx") and save_attachment(fn, part.get_payload(decode=True)):
                print(f"  [Gmail] PRODAC spreadsheet {fn}", flush=True)
    M.logout()
    return saved


def _all_mail(M):
    """The archive folder, found by its \\All flag: its name depends on the account's
    language ('[Gmail]/All Mail', '[Gmail]/Todos', ...). Falls back to INBOX."""
    typ, boxes = M.list()
    for b in boxes if typ == "OK" else []:
        line = b.decode("utf-8", "replace")
        if "\\All" in line:
            name = re.search(r'"([^"]+)"\s*$', line) or re.search(r"(\S+)\s*$", line)
            return f'"{name[1]}"'
    return "INBOX"

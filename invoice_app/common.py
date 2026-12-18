import re
from datetime import datetime
from pathlib import Path

import pdfplumber

from .config import INVOICE_DIR


def num(s):
    """'1.234,56 €' / '28.76€' / '-7,24 €' -> float."""
    if s is None:
        return None
    if isinstance(s, (int, float)):
        return float(s)
    s = re.sub(r"[^\d,.\-]", "", str(s))
    if not s or s in "-.,":
        return None
    if "," in s and "." in s:
        s = s.replace(".", "").replace(",", ".") if s.rfind(",") > s.rfind(".") else s.replace(",", "")
    elif "," in s:
        s = s.replace(",", ".")
    try:
        return round(float(s), 2)
    except ValueError:
        return None


def iso_date(s):
    """'18/12/2026' or '18/12/2026 03:43:29' -> '2026-12-18'."""
    if not s:
        return None
    m = re.search(r"(\d{1,2})[/.-](\d{1,2})[/.-](\d{4})", s)
    if m:
        return f"{m[3]}-{int(m[2]):02d}-{int(m[1]):02d}"
    m = re.search(r"(\d{4})-(\d{2})-(\d{2})", s)
    return m[0] if m else None


def safe(s):
    return re.sub(r"[^\w.\-]+", "_", s).strip("_")


def invoice_path(supplier, date_iso, invoice_no, ext=".pdf") -> Path:
    month = (date_iso or "sin-fecha")[:7]
    d = INVOICE_DIR / supplier / month
    d.mkdir(parents=True, exist_ok=True)
    return d / f"{(date_iso or '')}_{safe(invoice_no)}{ext}"


def _fix_mojibake(text: str) -> str:
    """Some PDFs store UTF-8 bytes as Latin-1 ('ESTIMULACIÃ\\x93N' -> 'ESTIMULACIÓN')."""
    def fix(m):
        try:
            return m[0].encode("latin-1").decode("utf-8")
        except UnicodeError:
            return m[0]
    return re.sub(r"[\u00c2\u00c3][\u0080-\u00bf]", fix, text)


def pdf_text(path) -> str:
    try:
        with pdfplumber.open(path) as pdf:
            text = "\n".join((p.extract_text() or "") for p in pdf.pages)
    except Exception:
        return ""
    if not text.strip():                     # scanned invoice: no text layer, read it by OCR
        try:
            from .ocr import pdf_ocr_text
            text = pdf_ocr_text(path)
        except Exception:
            text = ""
    return _fix_mojibake(text)


def pdf_tables(path):
    out = []
    try:
        with pdfplumber.open(path) as pdf:
            for p in pdf.pages:
                out.extend(p.extract_tables() or [])
    except Exception:
        pass
    return out


def guess_brand(description: str, known_brands=()):
    """Brand = a known brand at the start of the text, else the leading UPPERCASE words."""
    if not description:
        return None
    import unicodedata
    plain = lambda s: unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().upper()
    d = description.strip()
    up = plain(d)
    for b in sorted(known_brands, key=len, reverse=True):
        pb = plain(b)
        if up.startswith(pb + " ") or up == pb:
            return b
    words = []
    for w in d.split():
        letters = re.sub(r"[^A-Za-zÀ-ÿ]", "", w)
        if letters and letters.isupper() and len(letters) > 1 or (words and w in ("&", "DE", "DEL")):
            words.append(w)
        else:
            break
    return " ".join(words) or None


def download(ctx, url, dest: Path) -> bool:
    """Download with the logged-in browser session. Returns True if a PDF/file was saved."""
    r = ctx.request.get(url, timeout=90000)
    body = r.body()
    # Dreamlove's invoice link returns a small page that first asks an internal
    # server to build the PDF, then redirects to the real download.
    if b"generar_pdf_factura.php" in body[:3000] and b"document.location" in body:
        page = body.decode("utf-8", "replace")
        gen = re.search(r'url:\s*"([^"]+)"[\s\S]*?data:\s*"([^"]+)"', page)
        loc = re.search(r"document\.location\s*=\s*'([^']+)'", page)
        if gen and loc:
            try:
                ctx.request.get(f"{gen[1]}?{gen[2]}", timeout=90000)
            except Exception:
                pass                       # the redirect target still works if the PDF exists
            base = re.match(r"https?://[^/]+", url)[0]
            r = ctx.request.get(f"{base}/{loc[1].lstrip('/')}", timeout=90000)
            body = r.body()
    if r.status != 200 or len(body) < 200 or body[:15].lower().startswith(b"<!doctype html"):
        return False
    dest.write_bytes(body)
    return True

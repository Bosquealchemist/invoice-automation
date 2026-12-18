"""Developer helper: download one sample invoice per supplier and dump its text,
to check that the session works and to tune the PDF parsers."""
import sys
from pathlib import Path

import pdfplumber

from .browser import open_context

SAMPLES = {
    "Dreamlove": ("https://store.dreamlove.es/mf-1-50-mis_facturas/", "table a[href*='generar_pdf_factura']"),
    "Lovecherry": ("https://www.lovecherry.es/gb/module/customerattachment/default", "table a[href*='customerattachment/up']"),
    "BTS": ("https://www.btswholesaler.com/es/area/myorderinvoices", "table a[href*='invoice/generate']"),
    "NovaEngel": ("https://drop.novaengel.com/es/Pedido/Estado?page=1&rows=100", "a[href*='getinvoice']"),
}


def main(out_dir: str):
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    with open_context(headless=True) as ctx:
        page = ctx.new_page()
        for name, (url, sel) in SAMPLES.items():
            try:
                page.goto(url, timeout=60000)
                if name == "NovaEngel":
                    page.click("button[type=submit]:has-text('Buscar')")
                    page.wait_for_selector(sel, timeout=30000)
                links = page.locator(sel)
                n = links.count()
                print(f"[{name}] url={page.url} links={n}")
                if not n:
                    continue
                href = links.first.get_attribute("href")
                full = href if href.startswith("http") else page.url.split("/", 3)[0] + "//" + page.url.split("/")[2] + href
                resp = ctx.request.get(full, timeout=60000)
                body = resp.body()
                f = out / f"{name}.pdf"
                f.write_bytes(body)
                print(f"  {resp.status} {resp.headers.get('content-type')} {len(body)} bytes")
                if body[:4] == b"%PDF":
                    with pdfplumber.open(f) as pdf:
                        txt = "\n".join((p.extract_text() or "") for p in pdf.pages)
                    (out / f"{name}.txt").write_text(txt, encoding="utf-8")
            except Exception as e:
                print(f"[{name}] ERROR {e}")


if __name__ == "__main__":
    main(sys.argv[1])

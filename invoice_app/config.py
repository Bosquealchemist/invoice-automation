"""Paths and constants. Nothing secret lives here: logins are kept in the
browser profile folder (.profile/), which is never committed."""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PROFILE_DIR = ROOT / ".profile"          # persistent browser session (cookies)
INVOICE_DIR = ROOT / "Facturas"          # Facturas/<Supplier>/<YYYY-MM>/<file>.pdf
DATA_DIR = ROOT / "data"
DB_PATH = DATA_DIR / "invoices.sqlite"
SHEET_QUEUE = DATA_DIR / "sheet_queue.json"   # rows waiting to be written to Google Sheets
LOG_DIR = ROOT / "logs"

SPREADSHEET_ID = "1s1izvx-0-SRWjvQXWR1SFY4tKMbUX-6Sih0y4ZHPSFI"

LOGIN_URLS = {
    "NovaEngel": "https://drop.novaengel.com/es/Pedido/Estado?page=1&rows=100",
    "BTS": "https://www.btswholesaler.com/es/area/myorderinvoices",
    "Lovecherry": "https://www.lovecherry.es/gb/module/customerattachment/default",
    "Dreamlove": "https://store.dreamlove.es/mf-1-50-mis_facturas/",
    "TEMU": "https://seller-eu.temu.com/orders.html",
}

# Prefix used in the TEMU "Contribution SKU" for each supplier, e.g. ENGEL-219893
TEMU_SKU_PREFIX = {
    "ENGEL": "NovaEngel",
    "BTS": "BTS",
    "LC": "Lovecherry",
    "LOVECHERRY": "Lovecherry",
    "DL": "Dreamlove",
    "DREAMLOVE": "Dreamlove",
    "PRODAC": "PRODAC",
}

SHEET_INVOICES = "Facturas"
SHEET_LINES = "Líneas"
INVOICE_HEADERS = [
    "Proveedor", "Nº factura", "Fecha factura", "Nº pedido proveedor",
    "Base imponible (€)", "IVA (€)", "Total (€)", "TEMU PO", "CP envío", "Archivo", "Descargado",
]
LINE_HEADERS = [
    "Proveedor", "Nº factura", "Fecha factura", "Línea", "Ref / EAN", "Marca", "Descripción",
    "Cantidad", "Precio unit. (€)", "Importe (€)", "TEMU PO", "TEMU tienda",
]

for d in (INVOICE_DIR, DATA_DIR, LOG_DIR):
    d.mkdir(parents=True, exist_ok=True)

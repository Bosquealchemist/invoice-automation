# Invoice automation — Bussola Brands

Downloads supplier invoices every day, files them in folders, records every
invoice and product line in Google Sheets, and links each supplier invoice to
the TEMU Seller Center PO it fulfilled.

| Source | What is collected |
|---|---|
| Nova Engel (drop.novaengel.com) | Invoice PDF per order, product lines (EAN, description, qty, price) |
| BTS Wholesaler | Invoices and credit notes (PDF) |
| Lovecherry | Invoices from "My attachments" (PDF) |
| Dreamlove | Invoices from "Mis facturas" (PDF + table totals); delivery postcode from the order PDF in "Mis pedidos" |
| Gmail (the invoices account, via IMAP app password) | PDF attachments of e-mails that look like invoices, searched in the whole archive. Copies from suppliers that are downloaded from their websites are skipped; notarial deeds are skipped |
| PRODAC (by e-mail) | Scanned invoices, read with the OCR built into Windows. Totals are kept only when base x VAT rate checks out; the delivery postcode is read when legible |
| TEMU Seller Center (seller-eu) | "All orders" report, used to match POs |

## Output

* `Facturas/<Proveedor>/<YYYY-MM>/<fecha>_<nº factura>.pdf`
* `data/invoices.sqlite`: what has been downloaded (prevents duplicates)
* `data/sheet_queue.json`: new rows for the Google Sheet tabs **Facturas** (one row per
  invoice: base, IVA, total, TEMU PO) and **Líneas** (one row per product: brand,
  description, qty, price, TEMU PO). The Claude daily task appends them.

`Facturas/`, `data/`, `logs/` and `.profile/` are in `.gitignore`: invoices,
customer data and login sessions never go to GitHub.

## Setup (once)

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt
.\.venv\Scripts\python -m invoice_app login                 # sign in to the 4 suppliers + TEMU in Edge
.\.venv\Scripts\python -m invoice_app set-password Dreamlove # Dreamlove forgets sessions
.\.venv\Scripts\python -m invoice_app set-password Gmail     # Gmail address + app password
```

Passwords are stored in Windows Credential Manager (service `invoice_app`), never in files.

## Commands

```powershell
.\.venv\Scripts\python -m invoice_app run          # daily: new invoices + TEMU match
.\.venv\Scripts\python -m invoice_app run --all    # backfill the whole history
.\.venv\Scripts\python -m invoice_app run --all BTS Lovecherry   # only some sources
.\.venv\Scripts\python -m invoice_app temu --all   # re-import TEMU orders and re-match
.\.venv\Scripts\python -m invoice_app temu-import <file.csv> [store]   # load a report saved by hand
.\.venv\Scripts\python -m invoice_app status       # counts per supplier
```

## TEMU orders report

TEMU Seller Center signs out automated browsers, so the automatic download
usually fails. The reliable way: in Seller Center > Order reports, request
**All orders / CSV** and download it to **Downloads**. Every run imports any
`order_export*.csv` found there and moves it into `data/` (it holds customer
data). A report has no store column: put the store name in the file name
(e.g. `order_export Love Boutique.csv`) for stores other than Bussola Brands.

## TEMU sales (buyer tax invoices) and P&L

Seller Center > Finances > Tax document library > **Buyer tax invoice** gives, per
store and date range, a zip of the invoices issued to TEMU customers. The daily
Claude task requests it for each store (Bussola Brands, Love Boutique, PuraVita
Casa) in Chrome, which saves `<from>-<to>-invoice.zip` in Downloads. The run then:

* reads each PDF with the Windows OCR (`temu_sales.py`): invoice number, PO, order
  and invoice dates, products, shipping, base, VAT and total (base + VAT is checked
  against the total);
* files it as `Facturas/TEMU Ventas/<tienda>/<YYYY-MM>/<fecha>_<nº factura>.pdf`
  (the store comes from the PO in the orders reports, then from the seller number
  in the invoice number);
* moves the zip to `data/temu_invoice_zips/` (it holds customer addresses).

Google Sheet tabs added for this (existing tabs and rows are never changed):

| Tab | Content |
|---|---|
| **P&L** | Per month: sales, supplier purchases, gross margin, VAT charged / paid / to settle; per store and month: margin of each sale against its matched supplier invoice. All formulas. |
| **Ventas TEMU** | One row per sales invoice; supplier cost, supplier, margin and status are looked up by PO from Facturas |
| **Ventas líneas** | One row per product sold |
| Facturas, columns L-M | The sales invoice and sale amount of each supplier invoice's PO |

Notes:

* TEMU allows at most 14 days per request and the last selectable day is today − 3;
  the default range is already the last 14 days, so a daily request overlaps the
  previous ones and already-imported invoice numbers are skipped.
* Credit notes (`CN-...`) are stored with negative amounts, so they reduce the
  sales of the month they were issued.
* Claude in Chrome is used because it saves downloads without a dialog; Chrome must
  be open and signed in to seller-eu.temu.com when the daily task runs.
* If OCR loses the PO line, the PO is taken from the orders report (same store,
  same order date, closest product title).

```powershell
.\.venv\Scripts\python -m invoice_app temu-sales            # import zips waiting in Downloads
.\.venv\Scripts\python -m invoice_app temu-sales-dates      # latest sales invoice per store
.\.venv\Scripts\python -m invoice_app temu-sales-reparse    # re-read unsynced sales PDFs (--all for every one)
```

## How TEMU matching works

The TEMU listing SKU ("Contribution SKU") starts with the supplier code
(`ENGEL-219893`, `BTS-373878`). Every plausible pair (invoice, TEMU order item)
with the same supplier and delivery postcode, and the supplier order placed
-1..6 days after the TEMU order, is scored (buyer name, then a 1-day gap is
best). Pairs are assigned best-first and each TEMU item backs at most one invoice.
Cancelled TEMU orders are ignored.

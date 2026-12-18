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

## How TEMU matching works

The TEMU listing SKU ("Contribution SKU") starts with the supplier code
(`ENGEL-219893`, `BTS-373878`). Every plausible pair (invoice, TEMU order item)
with the same supplier and delivery postcode, and the supplier order placed
-1..6 days after the TEMU order, is scored (buyer name, then a 1-day gap is
best). Pairs are assigned best-first and each TEMU item backs at most one invoice.
Cancelled TEMU orders are ignored.

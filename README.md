# Invoice automation — Bussola Brands

Downloads supplier invoices every day, files them in folders, records every
invoice and product line in Google Sheets, and links each supplier invoice to
the TEMU Seller Center PO it fulfilled.

| Source | What is collected |
|---|---|
| Nova Engel (drop.novaengel.com) | Invoice PDF per order, product lines (EAN, description, qty, price) |
| BTS Wholesaler | Invoices and credit notes (PDF) |
| Lovecherry | Invoices from "My attachments" (PDF) |
| Dreamlove | Invoices from "Mis facturas" (PDF + table totals) |
| Gmail (the invoices account, via IMAP app password) | PDF attachments of e-mails that look like invoices |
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
.\.venv\Scripts\python -m invoice_app status       # counts per supplier
```

## How TEMU matching works

The TEMU listing SKU ("Contribution SKU") starts with the supplier code
(`ENGEL-219893`, `BTS-373878`). A supplier invoice is matched to the TEMU PO of the
same supplier with the same delivery postcode, ordered 0-6 days before the
supplier order; the buyer name breaks ties.

"""Command line entry point.

  python -m invoice_app login          open a browser to sign in to every site (once)
  python -m invoice_app run            download new invoices, parse them, queue Sheet rows
  python -m invoice_app run --all      same, but re-check the whole history (backfill)
  python -m invoice_app temu           read TEMU Seller Center orders and match PO numbers
  python -m invoice_app temu-import <file.csv> [store]   load a TEMU orders report saved by hand
  python -m invoice_app temu-sales     import TEMU buyer tax invoice zips from Downloads
  python -m invoice_app temu-sales-dates   latest buyer invoice date per store
  python -m invoice_app temu-fees      import TEMU fee invoices (temu-fees-*.json) from Downloads
  python -m invoice_app reparse [Supplier ...]   re-read saved PDFs (e.g. reparse PRODAC) and re-match TEMU
  python -m invoice_app temu-payments  import TEMU payments reports (fines, ads, other charges) from Downloads
  python -m invoice_app status         show counts
"""
import sys


def main(argv):
    cmd = argv[0] if argv else "run"
    if cmd == "login":
        from .browser import login_window
        login_window(argv[1:] or None)
    elif cmd == "set-password":
        from .credentials import set_password
        set_password(argv[1] if len(argv) > 1 else "Dreamlove")
    elif cmd == "probe":
        from .probe import main as probe
        probe(argv[1])
    elif cmd == "run":
        from .runner import run
        only = [a for a in argv[1:] if not a.startswith("--")] or None
        run(full="--all" in argv, only=only)
    elif cmd == "queue":
        from . import store
        n = store.write_sheet_queue(store.db(), full="--all" in argv)
        print(open(store.SHEET_QUEUE, encoding="utf-8").read()[:400])
    elif cmd == "mark-synced":
        from . import store
        store.mark_synced(store.db())
        print("Sheet sync recorded.")
    elif cmd == "reparse":
        from .runner import reparse
        reparse([a for a in argv[1:] if not a.startswith("--")] or None)
    elif cmd == "temu":
        from .temu import sync_temu
        sync_temu(full="--all" in argv)
    elif cmd == "temu-import":
        # temu-import <report.csv> [store name]
        from .temu import import_file
        print(import_file(argv[1], " ".join(argv[2:]) or "Bussola Brands"))
    elif cmd == "temu-orders":
        # import order reports waiting in Downloads, re-match, queue Sheet rows and the 'Pedidos TEMU' snapshot
        from . import store
        from .temu import import_downloads, match
        print(import_downloads())
        con = store.db()
        print("matched", match(con), "| queued", store.write_sheet_queue(con),
              "| orders snapshot", store.write_orders_snapshot(con))
    elif cmd == "temu-sales":
        # import TEMU buyer-invoice zips from Downloads and queue them for the Sheet
        from . import store
        from .temu_sales import import_downloads
        con = store.db()
        print(import_downloads(con))
        store.write_sheet_queue(con)
    elif cmd == "temu-fees":
        # import TEMU fee-invoice captures (temu-fees-*.json) from Downloads and queue them for the Sheet
        from . import store
        from .temu_fees import import_downloads
        con = store.db()
        print(import_downloads(con))
        store.write_sheet_queue(con)
    elif cmd == "temu-payments":
        # import TEMU payments reports (ES-<Store>-Reports-*.csv) from Downloads: fines and other charges
        from . import store
        from .temu_payments import import_downloads
        con = store.db()
        print(import_downloads(con))
        store.write_sheet_queue(con)
        print("orders snapshot", store.write_orders_snapshot(con))
    elif cmd == "temu-sales-reparse":
        from .temu_sales import reparse
        print("re-read", reparse(only_unsynced="--all" not in argv))
    elif cmd == "temu-sales-dates":
        # latest buyer invoice per store: the next request should start a few days before it
        from .temu_sales import last_dates
        print(last_dates())
    elif cmd == "status":
        from .store import status
        status()
    else:
        print(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])

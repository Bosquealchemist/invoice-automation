"""Daily run: download new invoices from every supplier, then write the queue of
rows for the Google Sheet. One supplier failing never stops the others."""
import json
import traceback
from datetime import datetime

from . import store
from .browser import open_context
from .config import LOG_DIR
from .suppliers import ALL


def reparse(suppliers=None):
    """Re-read every saved PDF with the current parsers (no downloading).
    Header values from the supplier website are kept; empty ones are filled.
    Nova Engel lines come from its website, so they are left alone.
    suppliers: only re-read these (e.g. ["PRODAC"]); default all."""
    from .common import pdf_text
    from .parsers import parse_lines
    con = store.db()
    n = 0
    for inv in [dict(r) for r in con.execute("SELECT * FROM invoices")]:
        if suppliers and inv["supplier"] not in suppliers:
            continue
        if not inv["file_path"] or not inv["file_path"].lower().endswith(".pdf"):
            continue
        p = parse_lines(inv["supplier"], pdf_text(inv["file_path"]))
        h = p["header"]
        extra = json.loads(inv["extra"] or "{}")
        for k in ("cp", "freight", "refs", "cps"):
            if h.get(k):
                extra[k] = h[k]
        for k in ("net", "vat", "total", "invoice_date", "order_ref"):
            if inv.get(k) in (None, "") and h.get(k) not in (None, ""):
                inv[k] = h[k]
        if h.get("credit_note"):          # credit notes: amounts are negative, whatever was stored before
            extra["credit_note"] = True
            if h.get("cancels"):
                extra["cancels"] = h["cancels"]
            if h.get("total") is not None:
                inv.update({k: h[k] for k in ("net", "vat", "total")})
            elif (inv.get("total") or 0) > 0:
                inv.update({k: -abs(inv[k]) for k in ("net", "vat", "total") if inv.get(k) is not None})
            elif inv.get("total") is None and h.get("cancels"):   # unreadable amounts: minus the cancelled invoice
                orig = con.execute("SELECT net, vat, total FROM invoices WHERE supplier=? AND invoice_no=?",
                                   (inv["supplier"], h["cancels"])).fetchone()
                if orig and orig["total"]:
                    inv.update({k: -abs(orig[k]) for k in ("net", "vat", "total") if orig[k] is not None})
        inv["extra"] = extra
        if inv["supplier"] == "NovaEngel":
            lines = [dict(r) for r in con.execute(
                "SELECT * FROM lines WHERE supplier=? AND invoice_no=? ORDER BY line_no",
                (inv["supplier"], inv["invoice_no"]))]
            for ln in lines:
                ln["brand"] = None
        else:
            lines = p["lines"]
        keep = {k: inv[k] for k in ("file_path", "source_url")}
        store.save_invoice(con, {**inv, **keep}, lines)
        n += 1
    from .prodac_orders import apply as prodac_apply
    from .temu import match
    p = prodac_apply(con)
    m = match(con)
    store.write_sheet_queue(con)
    print(f"re-parsed {n} invoices, {p} PRODAC postcodes from spreadsheets, matched {m} to TEMU")


def run(full=False, only=None):
    con = store.db()
    report = {"started": datetime.now().isoformat(timespec="seconds"), "full": full, "suppliers": {}}
    with open_context(headless=True) as ctx:
        try:
            from .suppliers import refresh_brands
            report["brands_known"] = refresh_brands(ctx)
        except Exception as e:
            report["brands_known"] = f"error: {e}"[:200]
        for name, fn in ALL.items():
            if only and name not in only:
                continue
            print(f"== {name}", flush=True)
            try:
                n = fn(ctx, con, full)
                report["suppliers"][name] = {"ok": True, "new": n}
            except Exception as e:
                traceback.print_exc()
                report["suppliers"][name] = {"ok": False, "error": str(e)[:300]}
        if not only or "Gmail" in only:
            print("== Gmail", flush=True)
            try:
                from .gmail import collect
                report["suppliers"]["Gmail"] = {"ok": True, "new": collect(con, full)}
            except Exception as e:
                traceback.print_exc()
                report["suppliers"]["Gmail"] = {"ok": False, "error": str(e)[:300]}
        imported = []
        try:
            if only and "TEMU" not in only:
                raise StopIteration
            # Reports saved by hand from Seller Center (Downloads/order_export-*.csv)
            from .temu import import_downloads, sync_temu_ctx
            imported = import_downloads()
            report["temu"] = sync_temu_ctx(ctx, con, full)
        except StopIteration:
            report["temu"] = {"ok": True, "skipped": True}
        except Exception as e:
            traceback.print_exc()
            report["temu"] = {"ok": False, "error": str(e)[:300],
                              "hint": "TEMU blocks the automated browser: download 'All orders' (CSV) in "
                                      "Seller Center > Order reports into Downloads; the next run imports it."}
        if imported:
            report["temu"]["imported_from_downloads"] = imported
        # Re-match every run (new invoices, PRODAC spreadsheets), even when the TEMU fetch failed
        try:
            from .prodac_orders import apply as prodac_apply
            from .temu import match
            report["prodac_orders"] = prodac_apply(con)
            report["matched"] = match(con)
        except Exception as e:
            traceback.print_exc()
            report["matched"] = f"error: {e}"[:200]
        # TEMU buyer tax invoices (sales), after the orders reports so each PO's store is known
        try:
            from .temu_sales import import_downloads as import_sales
            report["temu_sales"] = {"ok": True, **import_sales(con)}
        except Exception as e:
            traceback.print_exc()
            report["temu_sales"] = {"ok": False, "error": str(e)[:300]}
        try:
            from .temu_fees import import_downloads as import_fees
            report["temu_fees"] = {"ok": True, **import_fees(con)}
        except Exception as e:
            traceback.print_exc()
            report["temu_fees"] = {"ok": False, "error": str(e)[:300]}
        try:
            from .temu_payments import import_downloads as import_payments
            report["temu_payments"] = {"ok": True, **import_payments(con)}
        except Exception as e:
            traceback.print_exc()
            report["temu_payments"] = {"ok": False, "error": str(e)[:300]}
    report["sheet_rows_queued"] = store.write_sheet_queue(con)
    try:
        report["orders_snapshot"] = store.write_orders_snapshot(con)
    except Exception as e:
        traceback.print_exc()
        report["orders_snapshot"] = f"error: {e}"[:200]
    report["finished"] = datetime.now().isoformat(timespec="seconds")
    (LOG_DIR / f"run_{datetime.now():%Y%m%d_%H%M%S}.json").write_text(
        json.dumps(report, indent=1, ensure_ascii=False), encoding="utf-8")
    (LOG_DIR / "last_run.json").write_text(json.dumps(report, indent=1, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(report, indent=1, ensure_ascii=False))
    return report

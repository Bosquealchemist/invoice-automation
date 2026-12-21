"""One persistent Chrome profile shared by every scraper, so a login done once with
`python -m invoice_app login` is reused by the daily run.

Some sites (TEMU, Dreamlove) use session-only cookies, which a browser drops when
it closes. We therefore also save all cookies to .profile/session_cookies.json
when the browser closes and restore them when it opens. That folder is local
and never committed."""
import json
from contextlib import contextmanager

from playwright.sync_api import sync_playwright

from .config import PROFILE_DIR, LOGIN_URLS

COOKIE_FILE = PROFILE_DIR / "session_cookies.json"
CHANNEL = "chrome"   # the Google Chrome installed on Windows (was "msedge")


def _restore(ctx):
    if COOKIE_FILE.exists():
        try:
            ctx.add_cookies(json.loads(COOKIE_FILE.read_text(encoding="utf-8")))
        except Exception as e:
            print("could not restore cookies:", e)


def _save(ctx):
    try:
        COOKIE_FILE.write_text(json.dumps(ctx.cookies()), encoding="utf-8")
    except Exception as e:
        print("could not save cookies:", e)


@contextmanager
def open_context(headless: bool = True):
    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(
            str(PROFILE_DIR),
            channel=CHANNEL,
            headless=headless,
            accept_downloads=True,
            locale="es-ES",
            viewport={"width": 1400, "height": 900},
        )
        _restore(ctx)
        try:
            yield ctx
        finally:
            _save(ctx)
            ctx.close()


def login_window(sites=None):
    """Open a visible browser with one tab per site; the user signs in by hand.
    Cookies are saved every few seconds, so closing the window keeps the logins."""
    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(
            str(PROFILE_DIR), channel=CHANNEL, headless=False, locale="es-ES",
            viewport={"width": 1400, "height": 900})
        _restore(ctx)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        first = True
        for name, url in LOGIN_URLS.items():
            if sites and name not in sites:
                continue
            if not first:
                page = ctx.new_page()
            first = False
            try:
                page.goto(url, timeout=60000)
            except Exception as e:
                print(f"[{name}] could not open: {e}")
        print("Sign in on every tab, then close the browser window.", flush=True)
        closed = []
        ctx.on("close", lambda *_: closed.append(1))
        while not closed:
            try:
                _save(ctx)
                ctx.pages[0].wait_for_timeout(3000) if ctx.pages else None
                if not ctx.pages:
                    break
            except Exception:
                break
        print("Logins saved.")

"""Site passwords for sites that forget the session (Dreamlove).
Stored in Windows Credential Manager via `keyring` - never in files or Git.
Set them with:  python -m invoice_app set-password Dreamlove"""
import getpass

import keyring

SERVICE = "invoice_app"


def set_password(site):
    user = input(f"{site} usuario/email: ").strip()
    pwd = getpass.getpass(f"{site} contraseña (no se muestra): ")
    keyring.set_password(SERVICE, f"{site}:user", user)
    keyring.set_password(SERVICE, f"{site}:password", pwd)
    print(f"Guardado en el Administrador de credenciales de Windows ({SERVICE}/{site}).")


def get(site):
    u = keyring.get_password(SERVICE, f"{site}:user")
    p = keyring.get_password(SERVICE, f"{site}:password")
    return (u, p) if u and p else (None, None)


def dreamlove_login(page):
    """Called when Dreamlove shows its 'AUTENTICACIÓN REQUERIDA' page."""
    user, pwd = get("Dreamlove")
    if not user:
        raise RuntimeError("Dreamlove: not logged in and no saved password "
                           "(run: python -m invoice_app set-password Dreamlove)")
    page.locator("input[placeholder='Usuario']").first.fill(user)
    page.locator("input[type=password]").first.fill(pwd)
    page.locator("button:has-text('entrar'), input[type=submit]").first.click()
    page.wait_for_load_state("networkidle", timeout=60000)

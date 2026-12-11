"""Playwright automation: log into Dhan web, download positions CSV.

Usage:
    python scripts/dhan_browser_positions.py --headless
    python scripts/dhan_browser_positions.py --headed   # see browser

Environment variables (set once with setx):
    DHAN_CLIENT_ID   = <your Dhan client id>
    DHAN_PASSWORD    = <your Dhan password>
    DHAN_TOTP_SECRET = <your Google Authenticator secret>
"""

import os
import sys
import argparse
from pathlib import Path
from datetime import date

# Add project root for imports
sys.path.insert(0, str(Path(__file__).parent.parent))

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    print("Playwright not installed. Run:")
    print("  pip install playwright")
    print("  playwright install chromium")
    sys.exit(1)


# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------
DOWNLOAD_DIR = Path(r"C:\Users\hp\OneDrive\Personal\Investment\Grok\Investment\Email_Downloads\new")
DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)

DHAN_LOGIN_URL = "https://dhan.co/login"
DHAN_POSITIONS_URL = "https://dhan.co/positions"


def get_credentials() -> tuple[str, str, str]:
    """Read credentials from environment."""
    client_id = os.getenv("DHAN_CLIENT_ID")
    password = os.getenv("DHAN_PASSWORD")
    totp_secret = os.getenv("DHAN_TOTP_SECRET")
    if not all([client_id, password, totp_secret]):
        missing = []
        if not client_id: missing.append("DHAN_CLIENT_ID")
        if not password: missing.append("DHAN_PASSWORD")
        if not totp_secret: missing.append("DHAN_TOTP_SECRET")
        raise RuntimeError(f"Missing env vars: {', '.join(missing)}. Set with setx.")
    return client_id, password, totp_secret


def generate_totp(secret: str) -> str:
    """Generate TOTP code from base32 secret."""
    import base64
    import hmac
    import hashlib
    import time
    key = base64.b32decode(secret.upper() + "=" * (-len(secret) % 8))
    counter = int(time.time()) // 30
    msg = counter.to_bytes(8, "big")
    hmac_digest = hmac.new(key, msg, hashlib.sha1).digest()
    offset = hmac_digest[-1] & 0x0F
    code = ((hmac_digest[offset] & 0x7F) << 24 |
            (hmac_digest[offset + 1] & 0xFF) << 16 |
            (hmac_digest[offset + 2] & 0xFF) << 8 |
            (hmac_digest[offset + 3] & 0xFF)) % 1_000_000
    return f"{code:06d}"


def run(headless: bool = True) -> Path:
    """Run browser automation, return path to downloaded CSV."""
    client_id, password, totp_secret = get_credentials()

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=headless, slow_mo=500 if not headless else 0)
        context = browser.new_context(accept_downloads=True)
        page = context.new_page()

        try:
            # ----- Login -----
            print("Navigating to login page...")
            page.goto(DHAN_LOGIN_URL, wait_until="networkidle")
            page.wait_for_selector('input[placeholder*="Client ID" i], input[name*="client" i]', timeout=15000)

            print("Filling credentials...")
            page.fill('input[placeholder*="Client ID" i], input[name*="client" i]', client_id)
            page.fill('input[type="password"]', password)
            page.click('button:has-text("Login"), button[type="submit"]')

            # Wait for TOTP page
            page.wait_for_selector('input[placeholder*="OTP" i], input[placeholder*="2FA" i], input[name*="otp" i]', timeout=15000)
            totp = generate_totp(totp_secret)
            print(f"Generated TOTP: {totp}")
            page.fill('input[placeholder*="OTP" i], input[placeholder*="2FA" i], input[name*="otp" i]', totp)
            page.click('button:has-text("Verify"), button:has-text("Submit"), button[type="submit"]')

            # Wait for dashboard
            page.wait_for_url("**/dashboard**", timeout=30000)
            print("Logged in successfully")

            # ----- Go to Positions -----
            print("Navigating to Positions...")
            page.goto(DHAN_POSITIONS_URL, wait_until="networkidle")

            # Wait for table or download button
            page.wait_for_selector('table, [role="table"], .positions-table', timeout=15000)

            # ----- Download CSV -----
            print("Triggering download...")
            # Try multiple possible download button selectors
            download_btn_selectors = [
                'button:has-text("Download")',
                'button:has-text("Export")',
                'a:has-text("Download")',
                'a:has-text("Export")',
                '[title*="Download" i]',
                '[title*="Export" i]',
                'button:has(svg) >> nth=0',  # often icon-only buttons
            ]
            downloaded = False
            for sel in download_btn_selectors:
                try:
                    btn = page.locator(sel).first
                    if btn.is_visible(timeout=2000):
                        with page.expect_download(timeout=30000) as download_info:
                            btn.click()
                        download = download_info.value
                        downloaded = True
                        break
                except Exception:
                    continue

            if not downloaded:
                raise RuntimeError("Could not find/click download button")

            # Save with dated filename
            today = date.today().isoformat()
            save_path = DOWNLOAD_DIR / f"positions_{today}.csv"
            download.save_as(save_path)
            print(f"Downloaded to: {save_path}")
            return save_path

        finally:
            context.close()
            browser.close()


def main():
    ap = argparse.ArgumentParser(description="Download Dhan positions CSV via browser")
    ap.add_argument("--headless", action="store_true", default=True, help="Run headless (default)")
    ap.add_argument("--headed", action="store_true", help="Show browser window")
    args = ap.parse_args()

    headless = not args.headed

    print("=" * 50)
    print("Dhan Positions CSV Downloader")
    print("=" * 50)

    try:
        path = run(headless=headless)
        print(f"\n✓ Success: {path}")
        print(f"\nNext: python scripts/import_new_downloads.py --apply")
    except Exception as e:
        print(f"\n✗ Error: {e}")
        sys.exit(1)


if __name__ == "__main__":
    main()
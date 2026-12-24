"""Automated LinkedIn login and Playwright session persistence."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent
ENV_FILE = PROJECT_ROOT / ".env"
load_dotenv(ENV_FILE, override=True)

SESSION_FILE = Path("session.json")
LINKEDIN_LOGIN_URL = "https://www.linkedin.com/login"
LINKEDIN_FEED_URL = "https://www.linkedin.com/feed/"

EMAIL_SELECTORS = [
    "#username",
    "input[name='session_key']",
    "input[autocomplete='username']",
    "input[aria-label*='Email' i]",
    "input[placeholder*='Email' i]",
    "form.login__form input[type='text']",
    "input[type='email']",
]

PASSWORD_SELECTORS = [
    "#password",
    "input[name='session_password']",
    "input[autocomplete='current-password']",
    "input[aria-label*='Password' i]",
    "input[placeholder*='Password' i]",
    "form.login__form input[type='password']",
    "input[type='password']",
]

SUBMIT_SELECTORS = [
    "form:has(input[type='password']) button[data-litms-control-urn*='login-submit']",
    "form.login__form button[type='submit']",
    "form:has(input[type='password']) button[type='submit']",
    "button[data-litms-control-urn*='login-submit']",
    "button.btn__primary--large[type='submit']",
    "button[aria-label='Sign in']",
]

SSO_EXCLUDED_BUTTON_KEYWORDS = (
    "microsoft",
    "google",
    "apple",
    "passkey",
    "one-time",
    "join now",
    "forgot",
)

GLOBAL_NAV_SELECTORS = [
    "nav.global-nav",
    "#global-nav",
    "header#global-nav",
    "nav[aria-label*='Primary']",
    "input[aria-label='Search']",
    "input[placeholder='Search']",
    "div.feed-identity-module",
    "div.scaffold-layout",
    "a[href*='/feed/']",
]

AUTH_BLOCK_URL_SEGMENTS = ("/login", "/uas/login", "/checkpoint", "/authwall", "/challenge")
AUTHENTICATED_URL_SEGMENTS = ("/feed", "/mynetwork", "/jobs", "/messaging", "/notifications", "/in/")


def _import_playwright():
    try:
        from playwright.sync_api import sync_playwright  # type: ignore[import-not-found]
        return sync_playwright
    except ImportError as exc:
        raise RuntimeError(
            "Playwright is not installed. Run `pip install -r requirements.txt` and `playwright install`."
        ) from exc


def has_valid_session_file(session_path: str | Path = SESSION_FILE) -> bool:
    """Return True if session.json exists and contains LinkedIn authentication cookies."""
    path = Path(session_path)
    if not path.exists() or path.stat().st_size == 0:
        return False
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        cookies = data.get("cookies", [])
        return any(c.get("name") == "li_at" and c.get("value") for c in cookies)
    except Exception:
        return False


def _context_has_li_at_cookie(context) -> bool:
    """Return True if Playwright BrowserContext holds a non-empty LinkedIn `li_at` session cookie."""
    if context is None:
        return False
    try:
        cookies = context.cookies(["https://www.linkedin.com"])
        return any(c.get("name") == "li_at" and bool(c.get("value")) for c in cookies)
    except Exception:
        return False


def is_logged_in(page, context=None) -> bool:
    """Check whether the current Playwright page/context shows an authenticated LinkedIn session."""
    try:
        current_url = (page.url or "").lower()
    except Exception:
        return False

    if not current_url or "linkedin.com" not in current_url:
        return False

    if any(seg in current_url for seg in AUTH_BLOCK_URL_SEGMENTS):
        return False

    if _context_has_li_at_cookie(context):
        return True

    if any(seg in current_url for seg in AUTHENTICATED_URL_SEGMENTS):
        return True

    for selector in GLOBAL_NAV_SELECTORS:
        try:
            loc = page.locator(selector).first
            if loc.count() > 0 and loc.is_visible():
                return True
        except Exception:
            continue

    return False


def _dismiss_cookie_banner(page) -> None:
    """Dismiss LinkedIn cookie/consent banner if it is covering the login form."""
    for sel in ("button[action-type='ACCEPT']", "button:has-text('Accept')"):
        try:
            btn = page.locator(sel).first
            if btn.count() > 0 and btn.is_visible():
                btn.click(timeout=1500)
                page.wait_for_timeout(300)
                return
        except Exception:
            continue


def _is_sso_or_oauth_button(btn) -> bool:
    """Return True if a button belongs to third-party SSO/OAuth (Microsoft, Google, Apple, etc.)."""
    parts: list[str] = []
    try:
        parts.append((btn.inner_text(timeout=500) or "").strip().lower())
    except Exception:
        pass
    try:
        parts.append((btn.get_attribute("aria-label") or "").strip().lower())
    except Exception:
        pass
    try:
        parts.append((btn.get_attribute("data-litms-control-urn") or "").strip().lower())
    except Exception:
        pass
    combined = " ".join(parts)
    if any(bad in combined for bad in SSO_EXCLUDED_BUTTON_KEYWORDS):
        return True
    # Also reject if explicit label says "continue with ..." or "sign in with ..."
    if "sign in with" in combined or "continue with" in combined:
        return True
    return False


def _click_login_submit(page) -> bool:
    """Click the credential form's Sign In button, explicitly skipping SSO/OAuth buttons."""
    targets = [page] + list(getattr(page, "frames", []))
    for target in targets:
        for submit_sel in SUBMIT_SELECTORS:
            try:
                btns = target.locator(submit_sel)
                for idx in range(min(btns.count(), 5)):
                    btn = btns.nth(idx)
                    if not btn.is_visible():
                        continue
                    if _is_sso_or_oauth_button(btn):
                        continue
                    btn.click(timeout=4000)
                    return True
            except Exception:
                continue

    # Fallback: press Enter directly on the visible password input to submit its owning form
    for target in targets:
        for pw_sel in PASSWORD_SELECTORS:
            try:
                locs = target.locator(pw_sel)
                for idx in range(min(locs.count(), 3)):
                    loc = locs.nth(idx)
                    if loc.is_visible():
                        loc.press("Enter", timeout=3000)
                        return True
            except Exception:
                continue
    return False


def _fill_first_visible(page, selectors: list[str], value: str, timeout_ms: int = 15000) -> bool:
    """Find a visible input matching selectors across page/frames and fill it without click interception."""
    deadline = time.monotonic() + (timeout_ms / 1000.0)
    while time.monotonic() < deadline:
        targets = [page] + list(getattr(page, "frames", []))
        for target in targets:
            for selector in selectors:
                try:
                    locs = target.locator(selector)
                    count = min(locs.count(), 5)
                    for idx in range(count):
                        loc = locs.nth(idx)
                        if not loc.is_visible():
                            continue
                        try:
                            loc.fill(value, timeout=3000)
                        except Exception:
                            loc.fill(value, timeout=3000, force=True)
                        # Verify value stuck; fall back to typing if framework ignored programmatic fill
                        try:
                            if loc.input_value(timeout=1000) == value:
                                return True
                        except Exception:
                            return True
                        loc.focus()
                        if hasattr(loc, "press_sequentially"):
                            loc.press_sequentially(value, delay=25)
                        else:
                            loc.type(value, delay=25)
                        return True
                except Exception:
                    continue
        page.wait_for_timeout(300)
    return False


def verify_session(session_path: str | Path = SESSION_FILE, headless: bool = True) -> bool:
    """Verify whether an existing session.json still authenticates with LinkedIn."""
    path = Path(session_path)
    if not has_valid_session_file(path):
        return False

    sync_playwright = _import_playwright()
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=headless)
        try:
            context = browser.new_context(storage_state=str(path))
            page = context.new_page()
            page.goto(LINKEDIN_FEED_URL, wait_until="domcontentloaded", timeout=30000)
            page.wait_for_timeout(2500)
            valid = is_logged_in(page, context=context)
            if valid:
                context.storage_state(path=str(path))
            return valid
        finally:
            browser.close()


def setup_linkedin_session(
    session_path: str | Path = SESSION_FILE,
    timeout_seconds: int = 180,
    force_relogin: bool = False,
) -> bool:
    """Automate headful LinkedIn login and save session cookies to session.json.

    Reloads .env before launching so recent edits are always picked up.
    If LINKEDIN_EMAIL and LINKEDIN_PASSWORD exist in .env, they are auto-filled.
    If LinkedIn presents 2FA or a verification prompt, the operator completes it in the
    visible browser window; once authenticated, cookies are saved to session.json.
    """
    load_dotenv(ENV_FILE, override=True)
    path = Path(session_path)

    if not force_relogin and has_valid_session_file(path):
        print("[LinkedIn Login] Existing session.json found. Verifying...")
        try:
            if verify_session(path, headless=True):
                print("[LinkedIn Login] Existing session.json is active and valid.")
                return True
        except Exception as exc:
            print(f"[LinkedIn Login] Session verification failed ({exc}); launching headful login...")

    email = os.getenv("LINKEDIN_EMAIL", "").strip().strip('"').strip("'")
    password = os.getenv("LINKEDIN_PASSWORD", "").strip().strip('"').strip("'")

    has_email = bool(email) and "example.com" not in email.lower()
    has_password = bool(password) and password != "your_linkedin_password"

    if not has_email or not has_password:
        print(
            "[LinkedIn Login] Warning: LINKEDIN_EMAIL or LINKEDIN_PASSWORD in .env is missing or placeholder; "
            "you can sign in manually in the opened browser."
        )

    sync_playwright = _import_playwright()

    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=False,
            args=["--disable-blink-features=AutomationControlled", "--start-maximized"],
        )
        try:
            context = browser.new_context(no_viewport=True)
            page = context.new_page()
            page.goto(LINKEDIN_LOGIN_URL, wait_until="domcontentloaded", timeout=45000)
            try:
                page.wait_for_load_state("networkidle", timeout=8000)
            except Exception:
                page.wait_for_timeout(1500)

            _dismiss_cookie_banner(page)

            # Handle case where LinkedIn immediately redirects if already signed in
            if not is_logged_in(page, context=context):
                email_filled = False
                if has_email:
                    email_filled = _fill_first_visible(page, EMAIL_SELECTORS, email, timeout_ms=15000)
                    if not email_filled:
                        print(f"[LinkedIn Login] Could not locate email input field on {page.url}; please enter email manually.")

                password_filled = False
                if has_password:
                    password_filled = _fill_first_visible(page, PASSWORD_SELECTORS, password, timeout_ms=10000)
                    if not password_filled:
                        print(f"[LinkedIn Login] Could not locate password input field on {page.url}; please enter password manually.")

                if password_filled and (email_filled or not has_email):
                    if not _click_login_submit(page):
                        print("[LinkedIn Login] Credentials filled; please click 'Sign in' manually.")

            print(
                "[LinkedIn Login] Complete login / any 2FA or verification prompt in the browser window. "
                f"Waiting up to {timeout_seconds}s for LinkedIn home feed..."
            )
            deadline = time.monotonic() + timeout_seconds
            while time.monotonic() < deadline:
                for open_page in list(context.pages):
                    if is_logged_in(open_page, context=context):
                        open_page.wait_for_timeout(1500)
                        path.parent.mkdir(parents=True, exist_ok=True)
                        context.storage_state(path=str(path))
                        print(f"[LinkedIn Login] Authenticated! Session saved to {path.resolve()}")
                        return True
                # Pump Playwright's sync event loop instead of blocking with time.sleep
                try:
                    page.wait_for_timeout(1000)
                except Exception:
                    time.sleep(1.0)

            print("[LinkedIn Login] Timed out waiting for LinkedIn authentication.")
            return False
        finally:
            browser.close()


if __name__ == "__main__":
    success = setup_linkedin_session()
    raise SystemExit(0 if success else 1)

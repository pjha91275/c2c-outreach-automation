"""Playwright LinkedIn scraper for US-based C2C recruiter posts (past 24 hours)."""

from __future__ import annotations

import re
import time
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit, urlunsplit

try:
    from bs4 import BeautifulSoup  # type: ignore[import-not-found]
except ImportError:
    BeautifulSoup = None  # type: ignore[assignment]

from client_config import (
    BENCH_EXCLUSION_PHRASES,
    CANDIDATE_ROLES,
    DEFAULT_C2C_EXCLUSIONS,
    DOMAIN_MISMATCH_TERMS,
    NON_USA_INDICATORS,
    US_STATE_CODES,
    USA_INDICATORS,
)
from db_manager import RECRUITERS_CSV, now_iso, upsert_recruiters
from linkedin_login import SESSION_FILE, has_valid_session_file

EMAIL_REGEX = re.compile(r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}")
US_CITY_STATE_REGEX = re.compile(
    r"\b[A-Z][a-zA-Z]+(?:\s+[A-Z][a-zA-Z]+)?,\s*(" + "|".join(sorted(US_STATE_CODES)) + r")\b"
)

INVALID_EMAIL_EXTENSIONS = (".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".css", ".js")


CARD_SELECTORS: list[str] = [
    "div.feed-shared-update-v2",
    "div[data-urn*='urn:li:activity']",
    "div[data-chameleon-result-urn]",
    "li.reusable-search__result-container",
    "div.fie-impression-container",
    "[data-view-name='feed-full-update']",
    "main div[role='listitem']:has(a[href*='/in/'])",
]
COMBINED_CARD_SELECTOR = ", ".join(CARD_SELECTORS)

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)


def build_search_query(role: str, exclusion_keywords: list[str] | None = None) -> str:
    """Build LinkedIn boolean search query using uppercase NOT exclusions."""
    exclusions = exclusion_keywords if exclusion_keywords is not None else DEFAULT_C2C_EXCLUSIONS
    seen_lower: set[str] = set()
    formatted_exclusions: list[str] = []

    for term in exclusions:
        cleaned = term.strip()
        if not cleaned:
            continue
        # Normalize hyphenated terms like Full-Time -> "Full Time" for LinkedIn boolean parser
        normalized = cleaned.replace("-", " ") if "-" in cleaned else cleaned
        key = normalized.lower()
        if key in seen_lower:
            continue
        seen_lower.add(key)
        if " " in normalized and not (normalized.startswith('"') and normalized.endswith('"')):
            formatted_exclusions.append(f'NOT "{normalized}"')
        else:
            formatted_exclusions.append(f"NOT {normalized}")
        # Cap boolean NOT clauses in URL to 5 so LinkedIn search parser does not zero out results
        if len(formatted_exclusions) >= 5:
            break

    role_clean = role.strip()
    role_part = f'"{role_clean}"' if " " in role_clean else role_clean
    parts = [role_part, "AND", "C2C"] + formatted_exclusions
    return " ".join(parts)


def build_search_url(query: str, geo_urn: str | None = None) -> str:
    """Construct LinkedIn content search URL filtered to past 24h and sorted by date."""
    encoded_kw = quote(query, safe="")
    url = (
        f"https://www.linkedin.com/search/results/content/"
        f"?keywords={encoded_kw}"
        f"&datePosted=%22past-24h%22"
        f"&sortBy=%22date_posted%22"
    )
    if geo_urn:
        urn_val = geo_urn if geo_urn.startswith("urn:") else f"urn:li:fsd_geo:{geo_urn}"
        url += f"&geoUrn={quote(urn_val, safe='')}"
    return url


def clean_post_url(url: str) -> str:
    """Strip tracking query parameters and fragments from a LinkedIn post URL."""
    if not url:
        return ""
    parsed = urlsplit(url.strip())
    return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, "", ""))


def _contains_term_word_boundary(text_lower: str, term: str) -> bool:
    escaped = re.escape(term.strip().lower())
    pattern = rf"(?<![a-z0-9]){escaped}(?![a-z0-9])"
    return re.search(pattern, text_lower) is not None


def is_usa_job(text: str) -> bool:
    """Return True if post represents a US-based role and does not match non-USA indicators."""
    if not text or not text.strip():
        return False

    text_lower = text.lower()
    for non_us in NON_USA_INDICATORS:
        if _contains_term_word_boundary(text_lower, non_us):
            return False

    if US_CITY_STATE_REGEX.search(text):
        return True

    for us_term in USA_INDICATORS:
        if _contains_term_word_boundary(text_lower, us_term):
            return True

    return False


def detect_declared_job_title(text: str) -> str:
    """Parse initial lines of a LinkedIn post to extract the declared job title."""
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    title_prefixes = ("role:", "title:", "position:", "job title:", "hiring:", "looking for", "urgent need:")
    for line in lines[:8]:
        low = line.lower()
        for prefix in title_prefixes:
            if low.startswith(prefix):
                return line
    for line in lines[:5]:
        if 4 <= len(line) <= 100 and "@" not in line and "http" not in line.lower():
            return line
    return lines[0] if lines else ""


def _infer_domain_bucket(allowed_domains: list[str] | None, primary_role: str) -> str:
    combined = " ".join(allowed_domains or []) + " " + primary_role
    low = combined.lower()
    if "java" in low or "spring" in low:
        return "java"
    if "data" in low or "ml" in low or "scientist" in low:
        return "data"
    if "react" in low or "frontend" in low or "ui" in low:
        return "react"
    return ""


def matches_strict_filter(
    text: str,
    allowed_domains: list[str] | None = None,
    primary_role: str = "",
) -> tuple[bool, str]:
    """Evaluate strict C2C filters on post text.

    Returns (passed, reason) where reason is one of:
      - 'ok'
      - 'bench_or_excluded'
      - 'non_usa'
      - 'mismatched_role'
    """
    if not text or not text.strip():
        return False, "bench_or_excluded"

    text_lower = text.lower()

    for phrase in BENCH_EXCLUSION_PHRASES:
        if _contains_term_word_boundary(text_lower, phrase):
            return False, "bench_or_excluded"

    if not is_usa_job(text):
        return False, "non_usa"

    # Domain mismatch check on declared title
    declared_title = detect_declared_job_title(text).lower()
    bucket = _infer_domain_bucket(allowed_domains, primary_role)
    if bucket and declared_title:
        title_has_allowed = any(
            _contains_term_word_boundary(declared_title, dom)
            for dom in (allowed_domains or [])
        )
        if not title_has_allowed:
            for mismatch in DOMAIN_MISMATCH_TERMS.get(bucket, []):
                if _contains_term_word_boundary(declared_title, mismatch):
                    return False, "mismatched_role"

    return True, "ok"


class _FallbackHTMLParser(HTMLParser):
    """Minimal HTMLParser fallback when beautifulsoup4 is not installed."""

    def __init__(self) -> None:
        super().__init__()
        self.anchors: list[tuple[str, str]] = []
        self.text_parts: list[str] = []
        self._current_href: str | None = None
        self._anchor_text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() == "a":
            attr_dict = dict(attrs)
            self._current_href = attr_dict.get("href") or ""
            self._anchor_text = []

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "a" and self._current_href is not None:
            self.anchors.append((self._current_href, " ".join("".join(self._anchor_text).split())))
            self._current_href = None
            self._anchor_text = []

    def handle_data(self, data: str) -> None:
        self.text_parts.append(data)
        if self._current_href is not None:
            self._anchor_text.append(data)


def _extract_anchors_and_text(raw_html: str) -> tuple[list[tuple[str, str]], str]:
    if BeautifulSoup is not None:
        soup = BeautifulSoup(raw_html, "html.parser")
        anchors = [
            (a.get("href", ""), " ".join(a.get_text(" ", strip=True).split()))
            for a in soup.find_all("a", href=True)
        ]
        return anchors, soup.get_text(separator=" ")

    parser = _FallbackHTMLParser()
    parser.feed(raw_html)
    return parser.anchors, " ".join(parser.text_parts)


def extract_emails_from_html_and_text(raw_html: str = "", plain_text: str = "") -> list[str]:
    """Extract unique valid emails checking mailto: links first, then whitespace-separated text nodes."""
    found: list[str] = []
    seen: set[str] = set()

    def _add_candidate(candidate: str) -> None:
        email = candidate.strip().strip(".,;:<>()[]{}\"'").lower()
        if not email or email in seen:
            return
        if any(email.endswith(ext) for ext in INVALID_EMAIL_EXTENSIONS):
            return
        if EMAIL_REGEX.fullmatch(email):
            seen.add(email)
            found.append(email)

    if raw_html:
        anchors, spaced_text = _extract_anchors_and_text(raw_html)
        for href, _ in anchors:
            if href.lower().startswith("mailto:"):
                addr = href.split(":", 1)[-1].split("?", 1)[0]
                _add_candidate(addr)

        for match in EMAIL_REGEX.findall(spaced_text):
            _add_candidate(match)

    if plain_text:
        for match in EMAIL_REGEX.findall(plain_text):
            _add_candidate(match)

    return found


def extract_recruiter_name_from_card_html(raw_html: str) -> str:
    """Extract recruiter name from /in/ LinkedIn profile anchor inside a post card."""
    if not raw_html:
        return "Hiring Recruiter"
    anchors, _ = _extract_anchors_and_text(raw_html)
    for href, text in anchors:
        if "/in/" not in href:
            continue
        if text and len(text) <= 80 and not text.lower().startswith("view "):
            cleaned = re.split(r"\s*[•|]\s*", text)[0].strip()
            if cleaned:
                return cleaned
        slug = href.split("/in/", 1)[-1].split("/", 1)[0].split("?", 1)[0]
        if slug:
            return " ".join(part.capitalize() for part in slug.split("-") if not part.isdigit()) or "Hiring Recruiter"
    return "Hiring Recruiter"


def _copy_post_url_via_menu(page, card) -> str:
    """Use the Three-Dots Clipboard Interceptor to extract the clean LinkedIn post URL."""
    try:
        card.scroll_into_view_if_needed(timeout=3000)
        page.evaluate(
            "(el) => el.scrollIntoView({block: 'center', inline: 'nearest'})",
            card.element_handle(),
        )
        page.wait_for_timeout(300)

        menu_btn = card.locator("button[aria-label*='control menu for post']").first
        if not menu_btn.is_visible(timeout=1500):
            menu_btn = card.locator("button.feed-shared-control-menu__trigger").first
        if not menu_btn.is_visible(timeout=1500):
            return ""

        page.evaluate("async () => { try { await navigator.clipboard.writeText(''); } catch (e) {} }")
        menu_btn.click(timeout=2000)
        page.wait_for_timeout(400)

        copy_item = page.locator("div.feed-shared-control-menu__content li, div[role='menu'] [role='menuitem']").filter(
            has_text=re.compile(r"Copy link", re.I)
        ).first
        if copy_item.is_visible(timeout=2000):
            copy_item.click(timeout=2000)
            page.wait_for_timeout(400)
            copied = page.evaluate("async () => { try { return await navigator.clipboard.readText(); } catch (e) { return ''; } }")
            if copied and "linkedin.com" in copied:
                return clean_post_url(copied)

        # Close menu if Copy link failed
        page.keyboard.press("Escape")
    except Exception:
        try:
            page.keyboard.press("Escape")
        except Exception:
            pass
    return ""


def _fallback_post_url_from_card(card) -> str:
    """Fallback to extracting data-urn activity URL if clipboard interception fails."""
    try:
        urn = card.get_attribute("data-urn") or ""
        if "urn:li:activity:" in urn:
            return f"https://www.linkedin.com/feed/update/{urn}/"
        link = card.locator("a[href*='/feed/update/'], a[href*='/posts/']").first
        if link.count() > 0:
            href = link.get_attribute("href") or ""
            if href.startswith("/"):
                href = "https://www.linkedin.com" + href
            return clean_post_url(href)
    except Exception:
        pass
    return ""


def _find_post_cards(page):
    """Locate LinkedIn post cards across classic and modern search DOM layouts."""
    for sel in CARD_SELECTORS:
        loc = page.locator(sel)
        try:
            if loc.count() > 0:
                return loc, sel
        except Exception:
            continue
    return page.locator(CARD_SELECTORS[0]), CARD_SELECTORS[0]


def _load_search_results_page(page, url: str, scroll_count: int) -> tuple[Any, str, int]:
    """Navigate to LinkedIn content search URL, wait for SPA hydration, expand posts, and return cards."""
    page.goto(url, wait_until="domcontentloaded", timeout=45000)

    if any(seg in page.url.lower() for seg in ("/login", "/authwall", "/checkpoint")):
        raise RuntimeError("LinkedIn session expired or hit a checkpoint. Please re-run Option 2 to login.")

    try:
        page.wait_for_selector(COMBINED_CARD_SELECTOR, timeout=12000)
    except Exception:
        page.wait_for_timeout(4000)

    for _ in range(scroll_count):
        try:
            see_more_btns = page.locator(
                "main button:has-text('See more'), "
                "main button:has-text('…more'), "
                "button.feed-shared-inline-show-more-text__see-more-less-toggle"
            )
            count = min(see_more_btns.count(), 25)
            for idx in range(count):
                try:
                    btn = see_more_btns.nth(idx)
                    if btn.is_visible():
                        btn.click(timeout=500)
                except Exception:
                    continue
        except Exception:
            pass

        page.evaluate("window.scrollBy(0, document.body.scrollHeight)")
        page.wait_for_timeout(1500)

    cards, matched_sel = _find_post_cards(page)
    return cards, matched_sel, cards.count()


def scrape_linkedin_posts(
    candidate_key: str,
    session_path: str | Path = SESSION_FILE,
    csv_path: str | Path = RECRUITERS_CSV,
    headless: bool = True,
    scroll_count: int = 6,
    max_posts_per_role: int = 30,
    save_mismatched: bool = True,
) -> dict[str, Any]:
    """Run Playwright LinkedIn search & extraction for a configured candidate profile."""
    if candidate_key not in CANDIDATE_ROLES:
        raise ValueError(f"Unknown candidate key: {candidate_key}")

    session_file = Path(session_path)
    if not has_valid_session_file(session_file):
        raise RuntimeError(
            f"Valid LinkedIn session not found at {session_file}. Run Option 2 (LinkedIn Login) first."
        )

    try:
        from playwright.sync_api import sync_playwright  # type: ignore[import-not-found]
    except ImportError as exc:
        raise RuntimeError(
            "Playwright is not installed. Run `pip install -r requirements.txt` and `playwright install`."
        ) from exc

    role_cfg = CANDIDATE_ROLES[candidate_key]
    search_roles: list[str] = role_cfg["search_roles"]
    exclusions: list[str] = role_cfg.get("exclusion_keywords", DEFAULT_C2C_EXCLUSIONS)
    allowed_domains: list[str] = role_cfg.get("allowed_domains", [])
    primary_role: str = role_cfg.get("primary_role", search_roles[0])

    collected_records: list[dict[str, Any]] = []
    stats = {
        "candidate_key": candidate_key,
        "roles_searched": 0,
        "cards_inspected": 0,
        "emails_found": 0,
        "accepted_pending": 0,
        "rejected_non_usa": 0,
        "rejected_bench": 0,
        "mismatched_role": 0,
        "added_to_csv": 0,
        "updated_in_csv": 0,
    }

    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=headless,
            args=["--disable-blink-features=AutomationControlled"],
        )
        try:
            context = browser.new_context(
                storage_state=str(session_file),
                permissions=["clipboard-read", "clipboard-write"],
                viewport={"width": 1366, "height": 900},
                user_agent=DEFAULT_USER_AGENT,
            )
            page = context.new_page()

            for role in search_roles:
                query = build_search_query(role, exclusions)
                url = build_search_url(query)
                print(f"[Scraper] Searching '{role}' -> {query}")
                stats["roles_searched"] += 1

                cards, matched_sel, total_found = _load_search_results_page(page, url, scroll_count=scroll_count)

                # Fallback: if strict boolean query returned 0 cards, try clean `"<Role>" C2C` and let Python filter
                if total_found == 0:
                    fallback_query = f'"{role.strip()}" C2C' if " " in role.strip() else f"{role.strip()} C2C"
                    if fallback_query != query:
                        print(f"[Scraper] 0 cards for strict boolean query; retrying broader search -> {fallback_query}")
                        fallback_url = build_search_url(fallback_query)
                        cards, matched_sel, total_found = _load_search_results_page(
                            page, fallback_url, scroll_count=scroll_count
                        )

                card_count = min(total_found, max_posts_per_role)
                print(f"[Scraper] Found {card_count} post cards for '{role}' (selector: {matched_sel}).")
                if card_count == 0:
                    try:
                        main_snippet = " ".join(page.locator("main").first.inner_text(timeout=2000).split())[:220]
                    except Exception:
                        main_snippet = ""
                    print(f"[Scraper] Debug -> URL: {page.url} | Page snippet: {main_snippet}")

                for idx in range(card_count):
                    card = cards.nth(idx)
                    stats["cards_inspected"] += 1
                    try:
                        raw_html = card.inner_html(timeout=2000)
                        plain_text = card.inner_text(timeout=2000)
                    except Exception:
                        continue

                    emails = extract_emails_from_html_and_text(raw_html=raw_html, plain_text=plain_text)
                    if not emails:
                        continue
                    stats["emails_found"] += len(emails)

                    passed, reason = matches_strict_filter(
                        plain_text,
                        allowed_domains=allowed_domains,
                        primary_role=primary_role,
                    )
                    if reason == "non_usa":
                        stats["rejected_non_usa"] += 1
                        continue
                    if reason == "bench_or_excluded":
                        stats["rejected_bench"] += 1
                        continue
                    if reason == "mismatched_role":
                        stats["mismatched_role"] += 1
                        if not save_mismatched:
                            continue

                    post_url = _copy_post_url_via_menu(page, card) or _fallback_post_url_from_card(card)
                    recruiter_name = extract_recruiter_name_from_card_html(raw_html)
                    status = "pending" if passed else "mismatched_role"
                    if passed:
                        stats["accepted_pending"] += len(emails)

                    for email in emails:
                        collected_records.append(
                            {
                                "recruiter_name": recruiter_name,
                                "recruiter_email": email,
                                "role": role,
                                "post_url": post_url,
                                "job_description": " ".join(plain_text.split()),
                                "email_sent_status": status,
                                "timestamp": now_iso(),
                            }
                        )

                page.wait_for_timeout(1000)
        finally:
            browser.close()

    if collected_records:
        added, updated = upsert_recruiters(collected_records, csv_path=csv_path)
        stats["added_to_csv"] = added
        stats["updated_in_csv"] = updated

    return stats

"""IMAP reply detector that scans Gmail inbox headers and syncs replied=1 to outreach history."""

from __future__ import annotations

import email
import imaplib
import os
from datetime import datetime, timedelta
from email.utils import parseaddr
from pathlib import Path

from dotenv import load_dotenv

from db_manager import HISTORY_CSV, load_history, mark_replied_by_emails

load_dotenv()

IMAP_HOST = "imap.gmail.com"
IMAP_PORT = 993


def get_oldest_unreplied_date(
    history_csv: str | Path = HISTORY_CSV,
    default_lookback_days: int = 30,
) -> datetime:
    """Determine the SINCE date boundary from the oldest unreplied sent email."""
    rows = load_history(history_csv)
    oldest: datetime | None = None
    for row in rows:
        if str(row.get("email_sent_status", "")).strip().lower() != "sent":
            continue
        if int(row.get("replied", 0) or 0) != 0:
            continue
        ts = str(row.get("timestamp", "")).strip()
        if not ts:
            continue
        try:
            dt = datetime.strptime(ts, "%Y-%m-%d %H:%M:%S")
        except ValueError:
            continue
        if oldest is None or dt < oldest:
            oldest = dt

    if oldest is None:
        return datetime.now() - timedelta(days=default_lookback_days)
    return oldest


def extract_sender_emails_from_headers(header_bytes_list: list[bytes]) -> set[str]:
    """Parse raw RFC822 header blocks and extract normalized lowercase sender email addresses."""
    senders: set[str] = set()
    for raw_bytes in header_bytes_list:
        if not raw_bytes:
            continue
        msg = email.message_from_bytes(raw_bytes)
        from_header = msg.get("From", "")
        _, addr = parseaddr(from_header)
        if addr and "@" in addr:
            senders.add(addr.strip().lower())
    return senders


def check_replies(
    history_csv: str | Path = HISTORY_CSV,
    batch_size: int = 100,
    default_lookback_days: int = 30,
) -> dict[str, int]:
    """Connect to Gmail IMAP, fetch inbox headers in batches of 100, and mark replied=1."""
    gmail_user = os.getenv("GMAIL_EMAIL", "").strip()
    gmail_pass = os.getenv("GMAIL_APP_PASSWORD", "").strip()

    if not gmail_user or "your_gmail" in gmail_user or not gmail_pass or "abcd efgh" in gmail_pass:
        raise RuntimeError("Valid GMAIL_EMAIL and GMAIL_APP_PASSWORD must be configured in .env.")

    since_dt = get_oldest_unreplied_date(history_csv, default_lookback_days=default_lookback_days)
    since_str = since_dt.strftime("%d-%b-%Y")

    mail = imaplib.IMAP4_SSL(IMAP_HOST, IMAP_PORT)
    try:
        mail.login(gmail_user, gmail_pass)
        mail.select("INBOX", readonly=True)

        status, data = mail.search(None, f"SINCE {since_str}")
        if status != "OK":
            raise RuntimeError(f"IMAP search failed with status: {status}")

        msg_ids = data[0].split() if data and data[0] else []
        found_senders: set[str] = set()

        for start in range(0, len(msg_ids), batch_size):
            batch = msg_ids[start : start + batch_size]
            id_range = b",".join(batch).decode("ascii")
            fetch_status, fetched = mail.fetch(
                id_range, "(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT IN-REPLY-TO DATE)])"
            )
            if fetch_status != "OK" or not fetched:
                continue

            header_blobs = [
                item[1]
                for item in fetched
                if isinstance(item, tuple) and len(item) >= 2 and isinstance(item[1], bytes)
            ]
            found_senders.update(extract_sender_emails_from_headers(header_blobs))

        updated = mark_replied_by_emails(found_senders, csv_path=history_csv)
        return {
            "messages_scanned": len(msg_ids),
            "unique_senders": len(found_senders),
            "replies_marked": updated,
        }
    finally:
        try:
            mail.close()
        except Exception:
            pass
        try:
            mail.logout()
        except Exception:
            pass

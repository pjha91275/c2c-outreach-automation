"""Flat CSV database manager with automatic schema validation and migration."""

from __future__ import annotations

import csv
from datetime import datetime
from pathlib import Path
from typing import Any

RECRUITERS_CSV = Path("recruiters.csv")
HISTORY_CSV = Path("email_sent_history.csv")

RECRUITERS_COLUMNS: list[str] = [
    "recruiter_name",
    "recruiter_email",
    "role",
    "post_url",
    "job_description",
    "email_sent_status",
    "timestamp",
]

RECRUITERS_DEFAULTS: dict[str, Any] = {
    "recruiter_name": "",
    "recruiter_email": "",
    "role": "",
    "post_url": "",
    "job_description": "",
    "email_sent_status": "pending",
    "timestamp": "",
}

HISTORY_COLUMNS: list[str] = [
    "recruiter_name",
    "recruiter_email",
    "role",
    "post_url",
    "candidate",
    "email_sent_status",
    "timestamp",
    "subject",
    "message_id",
    "followup_count",
    "last_followup_at",
    "replied",
]

HISTORY_DEFAULTS: dict[str, Any] = {
    "recruiter_name": "",
    "recruiter_email": "",
    "role": "",
    "post_url": "",
    "candidate": "",
    "email_sent_status": "sent",
    "timestamp": "",
    "subject": "",
    "message_id": "",
    "followup_count": 0,
    "last_followup_at": "",
    "replied": 0,
}


def now_iso() -> str:
    """Return current timestamp formatted as YYYY-MM-DD HH:MM:SS."""
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _normalize_row(row: dict[str, Any], columns: list[str], defaults: dict[str, Any]) -> dict[str, Any]:
    normalized: dict[str, Any] = {}
    for col in columns:
        val = row.get(col)
        if val is None or val == "":
            normalized[col] = defaults[col]
        else:
            normalized[col] = val
    return normalized


def ensure_csv_schema(
    csv_path: str | Path,
    columns: list[str],
    defaults: dict[str, Any],
) -> Path:
    """Create the CSV if missing or migrate its headers/columns non-destructively."""
    path = Path(csv_path)
    path.parent.mkdir(parents=True, exist_ok=True)

    if not path.exists() or path.stat().st_size == 0:
        with open(path, "w", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=columns)
            writer.writeheader()
        return path

    with open(path, "r", newline="", encoding="utf-8-sig") as fh:
        reader = csv.DictReader(fh)
        existing_headers = list(reader.fieldnames or [])
        rows = list(reader)

    if existing_headers != columns:
        migrated = [_normalize_row(r, columns, defaults) for r in rows]
        with open(path, "w", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=columns)
            writer.writeheader()
            writer.writerows(migrated)

    return path


def load_csv_rows(
    csv_path: str | Path,
    columns: list[str],
    defaults: dict[str, Any],
) -> list[dict[str, Any]]:
    """Ensure schema and return all rows as normalized dictionaries."""
    path = ensure_csv_schema(csv_path, columns, defaults)
    with open(path, "r", newline="", encoding="utf-8-sig") as fh:
        reader = csv.DictReader(fh)
        return [_normalize_row(r, columns, defaults) for r in reader]


def save_csv_rows(
    rows: list[dict[str, Any]],
    csv_path: str | Path,
    columns: list[str],
    defaults: dict[str, Any],
) -> Path:
    """Write rows safely to CSV using the canonical schema."""
    path = Path(csv_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    normalized = [_normalize_row(r, columns, defaults) for r in rows]
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    with open(tmp_path, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=columns)
        writer.writeheader()
        writer.writerows(normalized)
    tmp_path.replace(path)
    return path


def load_recruiters(csv_path: str | Path = RECRUITERS_CSV) -> list[dict[str, Any]]:
    """Load recruiters.csv with schema check/migration."""
    return load_csv_rows(csv_path, RECRUITERS_COLUMNS, RECRUITERS_DEFAULTS)


def save_recruiters(rows: list[dict[str, Any]], csv_path: str | Path = RECRUITERS_CSV) -> Path:
    """Save recruiters.csv with schema normalization."""
    return save_csv_rows(rows, csv_path, RECRUITERS_COLUMNS, RECRUITERS_DEFAULTS)


def upsert_recruiters(
    new_records: list[dict[str, Any]],
    csv_path: str | Path = RECRUITERS_CSV,
) -> tuple[int, int]:
    """Insert or update recruiter rows keyed by (recruiter_email.lower(), role.lower()).

    Returns (added_count, updated_count).
    """
    existing = load_recruiters(csv_path)
    index: dict[tuple[str, str], int] = {}
    for i, row in enumerate(existing):
        key = (str(row["recruiter_email"]).strip().lower(), str(row["role"]).strip().lower())
        index[key] = i

    added = 0
    updated = 0
    for rec in new_records:
        email = str(rec.get("recruiter_email", "")).strip().lower()
        role = str(rec.get("role", "")).strip().lower()
        if not email:
            continue
        key = (email, role)
        normalized = _normalize_row(
            {
                **rec,
                "recruiter_email": email,
                "timestamp": rec.get("timestamp") or now_iso(),
            },
            RECRUITERS_COLUMNS,
            RECRUITERS_DEFAULTS,
        )
        if key in index:
            idx = index[key]
            # Preserve sent/failed status if already processed, update JD/URL if richer
            if existing[idx]["email_sent_status"] == "pending" and normalized["email_sent_status"] != "pending":
                existing[idx]["email_sent_status"] = normalized["email_sent_status"]
            if len(str(normalized["job_description"])) > len(str(existing[idx]["job_description"])):
                existing[idx]["job_description"] = normalized["job_description"]
            if normalized["post_url"] and not existing[idx]["post_url"]:
                existing[idx]["post_url"] = normalized["post_url"]
            if normalized["recruiter_name"] and not existing[idx]["recruiter_name"]:
                existing[idx]["recruiter_name"] = normalized["recruiter_name"]
            updated += 1
        else:
            index[key] = len(existing)
            existing.append(normalized)
            added += 1

    save_recruiters(existing, csv_path)
    return added, updated


def update_recruiter_status(
    recruiter_email: str,
    status: str,
    role: str | None = None,
    csv_path: str | Path = RECRUITERS_CSV,
) -> bool:
    """Update email_sent_status for matching recruiter rows."""
    rows = load_recruiters(csv_path)
    target_email = recruiter_email.strip().lower()
    target_role = role.strip().lower() if role else None
    changed = False
    for row in rows:
        if str(row["recruiter_email"]).strip().lower() == target_email:
            if target_role is None or str(row["role"]).strip().lower() == target_role:
                row["email_sent_status"] = status
                changed = True
    if changed:
        save_recruiters(rows, csv_path)
    return changed


def load_history(csv_path: str | Path = HISTORY_CSV) -> list[dict[str, Any]]:
    """Load email_sent_history.csv with integer field coercion and schema migration."""
    rows = load_csv_rows(csv_path, HISTORY_COLUMNS, HISTORY_DEFAULTS)
    for row in rows:
        try:
            row["followup_count"] = int(row.get("followup_count", 0) or 0)
        except (TypeError, ValueError):
            row["followup_count"] = 0
        try:
            row["replied"] = int(row.get("replied", 0) or 0)
        except (TypeError, ValueError):
            row["replied"] = 0
    return rows


def save_history(rows: list[dict[str, Any]], csv_path: str | Path = HISTORY_CSV) -> Path:
    """Save email_sent_history.csv with schema normalization."""
    return save_csv_rows(rows, csv_path, HISTORY_COLUMNS, HISTORY_DEFAULTS)


def is_already_contacted(
    recruiter_email: str,
    candidate: str | None = None,
    csv_path: str | Path = HISTORY_CSV,
) -> bool:
    """Check whether recruiter_email (optionally for a specific candidate) was already sent."""
    target_email = recruiter_email.strip().lower()
    target_candidate = candidate.strip().lower() if candidate else None
    for row in load_history(csv_path):
        if str(row["recruiter_email"]).strip().lower() != target_email:
            continue
        if str(row["email_sent_status"]).strip().lower() != "sent":
            continue
        if target_candidate is None or str(row["candidate"]).strip().lower() == target_candidate:
            return True
    return False


def record_email_sent(
    record: dict[str, Any],
    csv_path: str | Path = HISTORY_CSV,
) -> None:
    """Append or update an outreach event in email_sent_history.csv."""
    rows = load_history(csv_path)
    email = str(record.get("recruiter_email", "")).strip().lower()
    candidate = str(record.get("candidate", "")).strip().lower()
    normalized = _normalize_row(
        {
            **record,
            "recruiter_email": email,
            "timestamp": record.get("timestamp") or now_iso(),
        },
        HISTORY_COLUMNS,
        HISTORY_DEFAULTS,
    )

    for i, row in enumerate(rows):
        if (
            str(row["recruiter_email"]).strip().lower() == email
            and str(row["candidate"]).strip().lower() == candidate
        ):
            rows[i] = normalized
            save_history(rows, csv_path)
            return

    rows.append(normalized)
    save_history(rows, csv_path)


def mark_replied_by_emails(
    sender_emails: set[str],
    csv_path: str | Path = HISTORY_CSV,
) -> int:
    """Mark matching recruiter records in email_sent_history.csv with replied=1."""
    normalized_senders = {e.strip().lower() for e in sender_emails if e}
    if not normalized_senders:
        return 0
    rows = load_history(csv_path)
    updated = 0
    for row in rows:
        rec_email = str(row["recruiter_email"]).strip().lower()
        if rec_email in normalized_senders and int(row.get("replied", 0)) == 0:
            row["replied"] = 1
            updated += 1
    if updated:
        save_history(rows, csv_path)
    return updated


def update_followup_record(
    recruiter_email: str,
    candidate: str,
    followup_timestamp: str | None = None,
    csv_path: str | Path = HISTORY_CSV,
) -> bool:
    """Increment followup_count and set last_followup_at for a contacted recruiter."""
    rows = load_history(csv_path)
    target_email = recruiter_email.strip().lower()
    target_candidate = candidate.strip().lower()
    changed = False
    for row in rows:
        if (
            str(row["recruiter_email"]).strip().lower() == target_email
            and str(row["candidate"]).strip().lower() == target_candidate
        ):
            row["followup_count"] = int(row.get("followup_count", 0)) + 1
            row["last_followup_at"] = followup_timestamp or now_iso()
            changed = True
    if changed:
        save_history(rows, csv_path)
    return changed

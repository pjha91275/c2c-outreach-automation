"""Threaded follow-up outreach sender using In-Reply-To and References headers."""

from __future__ import annotations

import os
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import requests
from dotenv import load_dotenv

from client_config import CLIENTS, FOLLOWUP_TEMPLATE, get_admin_email, get_team_lead_email
from db_manager import HISTORY_CSV, load_history, now_iso, update_followup_record
from gmail_sender import build_dynamic_hook, build_mime_message, send_smtp_message
from resume_customizer import is_placeholder_key, resolve_source_resume

load_dotenv()


def _find_client_by_name(candidate_name: str) -> tuple[str, dict[str, Any]] | tuple[None, None]:
    target = candidate_name.strip().lower()
    for key, profile in CLIENTS.items():
        if profile["name"].strip().lower() == target or key.lower() == target:
            return key, profile
    return None, None


def generate_ai_value_proposition(role: str, candidate: dict[str, Any]) -> str:
    """Use OpenRouter API (with model discovery and deterministic fallback) for a 1-2 sentence pitch."""
    load_dotenv(Path(__file__).resolve().parent / ".env", override=True)
    api_key = os.getenv("OPENROUTER_API_KEY", "").strip().strip('"').strip("'")
    configured_model = os.getenv("OPENROUTER_MODEL", "openrouter/free").strip().strip('"').strip("'") or "openrouter/free"
    if not is_placeholder_key(api_key):
        prompt = (
            f"Write a concise 1-to-2 sentence follow-up value proposition for a {role} C2C candidate "
            f"named {candidate['name']} with {candidate['experience']} experience and {candidate['work_auth']} "
            f"work authorization. Keep it professional, direct, and under 45 words."
        )
        for model_name in dict.fromkeys([configured_model, "openrouter/free"]):
            try:
                resp = requests.post(
                    "https://openrouter.ai/api/v1/chat/completions",
                    headers={
                        "Authorization": f"Bearer {api_key}",
                        "Content-Type": "application/json",
                    },
                    json={
                        "model": model_name,
                        "temperature": 0.4,
                        "messages": [{"role": "user", "content": prompt}],
                    },
                    timeout=30,
                )
                if resp.ok:
                    text = resp.json()["choices"][0]["message"]["content"].strip()
                    if text:
                        return text
            except Exception as exc:
                print(f"[Follow-Up] OpenRouter ({model_name}) failed ({exc}); trying fallback...")

    return build_dynamic_hook("", role)


def is_eligible_for_followup(
    row: dict[str, Any],
    days_ago: int = 7,
    exact_day_match: bool = True,
    reference_now: datetime | None = None,
) -> bool:
    """Check whether a sent history record qualifies for a threaded follow-up."""
    if str(row.get("email_sent_status", "")).strip().lower() != "sent":
        return False
    if int(row.get("followup_count", 0) or 0) != 0:
        return False
    if int(row.get("replied", 0) or 0) != 0:
        return False

    ts_str = str(row.get("timestamp", "")).strip()
    if not ts_str:
        return False

    try:
        sent_dt = datetime.strptime(ts_str, "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return False

    now_dt = reference_now or datetime.now()
    elapsed_days = (now_dt.date() - sent_dt.date()).days
    if exact_day_match:
        return elapsed_days == days_ago
    return elapsed_days >= days_ago


def send_threaded_followups(
    days_ago: int = 7,
    exact_day_match: bool = True,
    test_mode: bool = True,
    history_csv: str | Path = HISTORY_CSV,
    sleep_seconds: float = 3.0,
) -> dict[str, int]:
    """Scan email_sent_history.csv and send threaded follow-ups to eligible unanswered recruiters."""
    rows = load_history(history_csv)
    sender_email = os.getenv("GMAIL_EMAIL", "").strip()

    stats = {"eligible": 0, "sent": 0, "failed": 0, "dry_run": 0}

    for row in rows:
        if not is_eligible_for_followup(row, days_ago=days_ago, exact_day_match=exact_day_match):
            continue

        stats["eligible"] += 1
        rec_email = str(row["recruiter_email"]).strip().lower()
        rec_name = str(row.get("recruiter_name", "")).strip()
        role = str(row.get("role", "")).strip() or "Java Developer"
        candidate_name = str(row.get("candidate", "")).strip()
        orig_subject = str(row.get("subject", "")).strip() or f"C2C Submission | {role} | {candidate_name}"
        orig_message_id = str(row.get("message_id", "")).strip()

        _, client = _find_client_by_name(candidate_name)
        if client is None:
            client = next(iter(CLIENTS.values()))

        subject = orig_subject if orig_subject.lower().startswith("re:") else f"Re: {orig_subject}"
        greeting = rec_name.split()[0] if rec_name and rec_name.lower() not in ("hiring recruiter", "recruiter") else "Team"
        value_prop = generate_ai_value_proposition(role, client)

        body = FOLLOWUP_TEMPLATE.format(
            recruiter_greeting=greeting,
            role=role,
            value_proposition=value_prop,
            candidate_name=client["name"],
            work_auth=client["work_auth"],
            experience=client["experience"],
            phone=client["phone"],
            candidate_email=client["email"],
            linkedin=client["linkedin"],
        )

        try:
            resume_path = resolve_source_resume(client["resume_candidates"])
        except FileNotFoundError:
            resume_path = None

        ts = int(time.time())
        safe_cand = re.sub(r"[^A-Za-z0-9]+", "", client["name"])
        attachment_name = f"{safe_cand}_Resume_{ts}{resume_path.suffix}" if resume_path else None

        cc_list = [e for e in (client.get("email", ""), get_team_lead_email()) if e and "example.com" not in e]
        bcc_list = [e for e in (get_admin_email(),) if e]

        msg, _, recipients = build_mime_message(
            sender_email=sender_email or client["email"],
            to_email=rec_email,
            subject=subject,
            body_text=body,
            attachment_path=resume_path,
            attachment_filename=attachment_name,
            cc_emails=cc_list,
            bcc_emails=bcc_list,
            in_reply_to=orig_message_id or None,
            references=orig_message_id or None,
        )

        if test_mode:
            print(f"[TEST MODE Follow-Up] To: {rec_email} | Subject: {subject} | In-Reply-To: {orig_message_id}")
            stats["dry_run"] += 1
            continue

        try:
            send_smtp_message(msg, recipients)
            update_followup_record(rec_email, candidate_name, now_iso(), csv_path=history_csv)
            stats["sent"] += 1
            print(f"[Follow-Up] Sent threaded follow-up to {rec_email}")
            if sleep_seconds > 0:
                time.sleep(sleep_seconds)
        except Exception as exc:
            stats["failed"] += 1
            print(f"[Follow-Up] Failed sending follow-up to {rec_email}: {exc}")

    return stats

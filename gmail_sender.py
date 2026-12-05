"""Gmail SMTP outreach dispatcher with dynamic JD hooking, de-duplication, and MIME resume attachments."""

from __future__ import annotations

import os
import re
import smtplib
import time
from email.message import EmailMessage
from email.utils import make_msgid
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

from client_config import (
    CLIENTS,
    EMAIL_TEMPLATE,
    JD_KEYWORDS,
    get_admin_email,
    get_team_lead_email,
)
from db_manager import (
    HISTORY_CSV,
    RECRUITERS_CSV,
    is_already_contacted,
    load_recruiters,
    now_iso,
    record_email_sent,
    update_recruiter_status,
)
from resume_customizer import customize_resume_document, resolve_source_resume
from safi_customizer import customize_safi_resume
from tanuja_customizer import customize_tanuja_resume

load_dotenv()

SMTP_HOST = "smtp.gmail.com"
SMTP_STARTTLS_PORT = 587
SMTP_SSL_PORT = 465


def sanitize_ascii(text: str) -> str:
    """Strip non-ASCII characters to prevent Gmail 'noname' attachment and header issues."""
    return text.encode("ascii", errors="ignore").decode("ascii")


def extract_top_jd_keywords(job_description: str, limit: int = 3) -> list[str]:
    """Scan job description against JD_KEYWORDS and return top matching technologies."""
    if not job_description:
        return []
    jd_lower = job_description.lower()
    matches: list[str] = []
    for kw in JD_KEYWORDS:
        pattern = rf"(?<![a-z0-9]){re.escape(kw.lower())}(?![a-z0-9])"
        if re.search(pattern, jd_lower):
            matches.append(kw)
            if len(matches) >= limit:
                break
    return matches


def build_dynamic_hook(job_description: str, role: str) -> str:
    """Construct a contextual hook sentence highlighting top JD keyword matches."""
    top_kws = extract_top_jd_keywords(job_description, limit=3)
    if len(top_kws) >= 3:
        tech_str = f"{top_kws[0]}, {top_kws[1]}, and {top_kws[2]}"
    elif len(top_kws) == 2:
        tech_str = f"{top_kws[0]} and {top_kws[1]}"
    elif len(top_kws) == 1:
        tech_str = top_kws[0]
    else:
        return f"My hands-on engineering background in {role} aligns closely with the technical requirements in your post."

    return f"My hands-on experience with {tech_str} maps directly to what you are looking for in this {role} position."


def customize_resume(
    candidate_key: str,
    job_description: str,
    role: str = "",
    convert_to_pdf: bool = True,
) -> Path:
    """Dispatcher routing resume customization to client-specific or default customizer."""
    if candidate_key not in CLIENTS:
        raise ValueError(f"Unknown candidate key: {candidate_key}")

    client = CLIENTS[candidate_key]
    source_resume = resolve_source_resume(client["resume_candidates"])
    customizer_key = client.get("customizer", "default")

    if customizer_key == "safi":
        return customize_safi_resume(
            source_resume=source_resume,
            job_description=job_description,
            candidate_name=client["name"],
            role=role or "Java Developer",
            convert_to_pdf=convert_to_pdf,
        )
    if customizer_key == "tanuja":
        return customize_tanuja_resume(
            source_resume=source_resume,
            job_description=job_description,
            candidate_name=client["name"],
            role=role or "Data Scientist",
            convert_to_pdf=convert_to_pdf,
        )

    return customize_resume_document(
        source_resume=source_resume,
        job_description=job_description,
        candidate_name=client["name"],
        role=role,
        convert_to_pdf=convert_to_pdf,
    )


def build_mime_message(
    sender_email: str,
    to_email: str,
    subject: str,
    body_text: str,
    attachment_path: Path | None = None,
    attachment_filename: str | None = None,
    cc_emails: list[str] | None = None,
    bcc_emails: list[str] | None = None,
    in_reply_to: str | None = None,
    references: str | None = None,
) -> tuple[EmailMessage, str, list[str]]:
    """Construct a standards-compliant EmailMessage with sanitized attachment and threading headers."""
    msg = EmailMessage()
    message_id = make_msgid(domain="gmail.com")

    msg["From"] = sender_email
    msg["To"] = to_email
    msg["Subject"] = sanitize_ascii(subject)
    msg["Message-ID"] = message_id

    clean_cc = [e.strip() for e in (cc_emails or []) if e and e.strip() and e.strip().lower() != to_email.lower()]
    clean_bcc = [e.strip() for e in (bcc_emails or []) if e and e.strip()]

    if clean_cc:
        msg["Cc"] = ", ".join(clean_cc)

    if in_reply_to:
        msg["In-Reply-To"] = in_reply_to
        msg["References"] = references or in_reply_to

    msg.set_content(body_text)

    if attachment_path and Path(attachment_path).exists():
        path_obj = Path(attachment_path)
        raw_name = attachment_filename or path_obj.name
        safe_filename = re.sub(r"[^A-Za-z0-9._-]+", "_", sanitize_ascii(raw_name)).strip("_") or "Resume.pdf"
        ext = path_obj.suffix.lower()
        if ext == ".pdf":
            maintype, subtype = "application", "pdf"
        elif ext == ".docx":
            maintype, subtype = "application", "vnd.openxmlformats-officedocument.wordprocessingml.document"
        else:
            maintype, subtype = "application", "octet-stream"

        msg.add_attachment(
            path_obj.read_bytes(),
            maintype=maintype,
            subtype=subtype,
            filename=safe_filename,
        )

    all_recipients = [to_email] + clean_cc + clean_bcc
    return msg, message_id, all_recipients


def send_smtp_message(
    msg: EmailMessage,
    recipients: list[str],
    gmail_email: str | None = None,
    gmail_app_password: str | None = None,
    timeout: int = 25,
) -> None:
    """Send an EmailMessage via Gmail SMTP (port 587 STARTTLS with fallback to port 465 SSL)."""
    user = (gmail_email or os.getenv("GMAIL_EMAIL", "")).strip()
    password = (gmail_app_password or os.getenv("GMAIL_APP_PASSWORD", "")).strip()

    if not user or "your_gmail" in user or not password or "abcd efgh" in password:
        raise RuntimeError("Valid GMAIL_EMAIL and GMAIL_APP_PASSWORD must be configured in .env.")

    raw_bytes = msg.as_bytes()
    try:
        with smtplib.SMTP(SMTP_HOST, SMTP_STARTTLS_PORT, timeout=timeout) as server:
            server.ehlo()
            server.starttls()
            server.ehlo()
            server.login(user, password)
            server.sendmail(user, recipients, raw_bytes)
            return
    except (OSError, smtplib.SMTPException) as starttls_exc:
        print(f"[SMTP] STARTTLS port {SMTP_STARTTLS_PORT} failed ({starttls_exc}); falling back to SSL port {SMTP_SSL_PORT}...")

    with smtplib.SMTP_SSL(SMTP_HOST, SMTP_SSL_PORT, timeout=timeout) as server:
        server.login(user, password)
        server.sendmail(user, recipients, raw_bytes)


def _format_recruiter_greeting(recruiter_name: str) -> str:
    cleaned = (recruiter_name or "").strip()
    if not cleaned or cleaned.lower() in ("hiring recruiter", "recruiter", "unknown"):
        return "Team"
    return cleaned.split()[0]


def send_outreach_for_candidate(
    candidate_key: str,
    daily_limit: int = 25,
    test_mode: bool = True,
    recruiters_csv: str | Path = RECRUITERS_CSV,
    history_csv: str | Path = HISTORY_CSV,
    sleep_seconds: float = 3.0,
    convert_to_pdf: bool = True,
) -> dict[str, int]:
    """Process pending recruiters for a candidate, customize resumes, and send outreach emails."""
    if candidate_key not in CLIENTS:
        raise ValueError(f"Unknown candidate key: {candidate_key}")

    client = CLIENTS[candidate_key]
    candidate_name = client["name"]
    sender_email = os.getenv("GMAIL_EMAIL", "").strip() or client["email"]

    all_recruiters = load_recruiters(recruiters_csv)
    pending = [r for r in all_recruiters if str(r.get("email_sent_status", "")).lower() == "pending"]

    summary = {"eligible": 0, "skipped_duplicate": 0, "sent": 0, "failed": 0, "dry_run": 0}

    for rec in pending:
        if (summary["sent"] + summary["dry_run"]) >= daily_limit:
            break

        rec_email = str(rec["recruiter_email"]).strip().lower()
        rec_name = str(rec.get("recruiter_name", "")).strip()
        role = str(rec.get("role", "")).strip() or "Java Developer"
        post_url = str(rec.get("post_url", "")).strip()
        jd = str(rec.get("job_description", "")).strip()

        if is_already_contacted(rec_email, candidate=candidate_name, csv_path=history_csv):
            summary["skipped_duplicate"] += 1
            continue

        summary["eligible"] += 1

        try:
            tailored_path = customize_resume(
                candidate_key=candidate_key,
                job_description=jd,
                role=role,
                convert_to_pdf=convert_to_pdf,
            )
            ts = int(time.time())
            safe_cand = re.sub(r"[^A-Za-z0-9]+", "", candidate_name)
            attachment_name = f"{safe_cand}_Resume_{ts}{tailored_path.suffix}"

            dynamic_hook = build_dynamic_hook(jd, role)
            subject = f"C2C Submission | {role} | {candidate_name} ({client['experience']}, {client['work_auth']})"
            body = EMAIL_TEMPLATE.format(
                recruiter_greeting=_format_recruiter_greeting(rec_name),
                role=role,
                dynamic_hook=dynamic_hook,
                candidate_name=candidate_name,
                experience=client["experience"],
                location=client["location"],
                relocation=client["relocation"],
                work_auth=client["work_auth"],
                availability=client["availability"],
                phone=client["phone"],
                candidate_email=client["email"],
                linkedin=client["linkedin"],
            )

            cc_list = [e for e in (client.get("email", ""), get_team_lead_email()) if e and "example.com" not in e]
            bcc_list = [e for e in (get_admin_email(),) if e]

            msg, message_id, recipients = build_mime_message(
                sender_email=sender_email,
                to_email=rec_email,
                subject=subject,
                body_text=body,
                attachment_path=tailored_path,
                attachment_filename=attachment_name,
                cc_emails=cc_list,
                bcc_emails=bcc_list,
            )

            if test_mode:
                print(
                    f"[TEST MODE] Would send to {rec_email} | Subject: {subject} | "
                    f"Attachment: {attachment_name} | Hook: {dynamic_hook}"
                )
                summary["dry_run"] += 1
                continue

            send_smtp_message(msg, recipients)
            record_email_sent(
                {
                    "recruiter_name": rec_name,
                    "recruiter_email": rec_email,
                    "role": role,
                    "post_url": post_url,
                    "candidate": candidate_name,
                    "email_sent_status": "sent",
                    "timestamp": now_iso(),
                    "subject": subject,
                    "message_id": message_id,
                    "followup_count": 0,
                    "last_followup_at": "",
                    "replied": 0,
                },
                csv_path=history_csv,
            )
            update_recruiter_status(rec_email, "sent", role=role, csv_path=recruiters_csv)
            summary["sent"] += 1
            print(f"[Gmail Sender] Sent email to {rec_email} (Message-ID: {message_id})")

            if sleep_seconds > 0:
                time.sleep(sleep_seconds)

        except Exception as exc:
            summary["failed"] += 1
            print(f"[Gmail Sender] Failed sending to {rec_email}: {exc}")
            if not test_mode:
                record_email_sent(
                    {
                        "recruiter_name": rec_name,
                        "recruiter_email": rec_email,
                        "role": role,
                        "post_url": post_url,
                        "candidate": candidate_name,
                        "email_sent_status": "failed",
                        "timestamp": now_iso(),
                        "subject": f"C2C Submission | {role} | {candidate_name}",
                        "message_id": "",
                        "followup_count": 0,
                        "last_followup_at": "",
                        "replied": 0,
                    },
                    csv_path=history_csv,
                )
                update_recruiter_status(rec_email, "failed", role=role, csv_path=recruiters_csv)

    return summary

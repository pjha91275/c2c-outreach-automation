"""Interactive CLI console and automated batch orchestrator for C2C Recruitment & Outreach."""

from __future__ import annotations

import argparse
import os
from pathlib import Path

from dotenv import load_dotenv

from analytics import DEFAULT_REPORT_PATH, compute_pipeline_stats, export_analytics_html
from client_config import CANDIDATE_ROLES, CLIENTS
from db_manager import (
    HISTORY_COLUMNS,
    HISTORY_CSV,
    HISTORY_DEFAULTS,
    RECRUITERS_COLUMNS,
    RECRUITERS_CSV,
    RECRUITERS_DEFAULTS,
    ensure_csv_schema,
    load_recruiters,
)
from followup_sender import send_threaded_followups
from gmail_sender import customize_resume, send_outreach_for_candidate
from imap_reply_detector import check_replies
from linkedin_login import SESSION_FILE, has_valid_session_file, setup_linkedin_session
from linkedin_scraper import scrape_linkedin_posts
from resume_customizer import is_placeholder_key, resolve_source_resume

load_dotenv()

try:
    from rich.console import Console  # type: ignore[import-not-found]
    from rich.panel import Panel  # type: ignore[import-not-found]
    from rich.table import Table  # type: ignore[import-not-found]

    _CONSOLE = Console()
    _HAS_RICH = True
except ImportError:
    _CONSOLE = None
    _HAS_RICH = False


def _print(msg: str) -> None:
    if _HAS_RICH and _CONSOLE is not None:
        _CONSOLE.print(msg)
    else:
        print(msg)


def _banner() -> None:
    title = "LinkedIn & Gmail C2C Recruitment Automation System"
    if _HAS_RICH and _CONSOLE is not None:
        _CONSOLE.print(Panel.fit(f"[bold cyan]{title}[/bold cyan]\n[dim]Client Application Mode | US C2C Pipeline[/dim]"))
    else:
        print("=" * 60)
        print(title)
        print("=" * 60)


def validate_environment() -> bool:
    """Validate .env credentials, CSV schemas, LinkedIn session, and client resume templates."""
    load_dotenv(Path(__file__).resolve().parent / ".env", override=True)
    ensure_csv_schema(RECRUITERS_CSV, RECRUITERS_COLUMNS, RECRUITERS_DEFAULTS)
    ensure_csv_schema(HISTORY_CSV, HISTORY_COLUMNS, HISTORY_DEFAULTS)

    checks = [
        ("LINKEDIN_EMAIL", not is_placeholder_key(os.getenv("LINKEDIN_EMAIL"))),
        ("LINKEDIN_PASSWORD", not is_placeholder_key(os.getenv("LINKEDIN_PASSWORD"))),
        ("GMAIL_EMAIL", not is_placeholder_key(os.getenv("GMAIL_EMAIL"))),
        ("GMAIL_APP_PASSWORD", not is_placeholder_key(os.getenv("GMAIL_APP_PASSWORD"))),
        ("GEMINI_API_KEY", not is_placeholder_key(os.getenv("GEMINI_API_KEY"))),
        ("OPENROUTER_API_KEY", not is_placeholder_key(os.getenv("OPENROUTER_API_KEY"))),
        ("GROQ_API_KEY", not is_placeholder_key(os.getenv("GROQ_API_KEY"))),
        ("LinkedIn session.json", has_valid_session_file(SESSION_FILE)),
    ]

    for key, profile in CLIENTS.items():
        try:
            res_path = resolve_source_resume(profile["resume_candidates"])
            checks.append((f"Resume ({key}: {res_path})", True))
        except FileNotFoundError:
            checks.append((f"Resume ({key})", False))

    if _HAS_RICH and _CONSOLE is not None:
        table = Table(title="Environment & Setup Validation")
        table.add_column("Check", style="cyan")
        table.add_column("Status", style="bold")
        for name, ok in checks:
            table.add_row(name, "[green]OK[/green]" if ok else "[yellow]MISSING / PLACEHOLDER[/yellow]")
        _CONSOLE.print(table)
    else:
        for name, ok in checks:
            print(f"  [{'OK' if ok else 'MISSING'}] {name}")

    return True


def select_candidate() -> str:
    """Prompt user to choose a configured candidate profile key."""
    keys = list(CLIENTS.keys())
    _print("\nAvailable Client Candidates:")
    for idx, key in enumerate(keys, start=1):
        role = CANDIDATE_ROLES.get(key, {}).get("primary_role", "N/A")
        _print(f"  {idx}. {key} - {CLIENTS[key]['name']} ({role})")

    choice = input("Select candidate number or key [default 1]: ").strip()
    if not choice:
        return keys[0]
    if choice in CLIENTS:
        return choice
    if choice.isdigit() and 1 <= int(choice) <= len(keys):
        return keys[int(choice) - 1]
    raise ValueError(f"Invalid candidate selection: {choice}")


def inspect_pending_recruiters(limit: int = 20) -> list[dict]:
    """Display pending recruiter records from recruiters.csv."""
    rows = [r for r in load_recruiters(RECRUITERS_CSV) if str(r.get("email_sent_status", "")).lower() == "pending"]
    _print(f"\nPending Recruiter Records: {len(rows)}")
    if not rows:
        return rows

    if _HAS_RICH and _CONSOLE is not None:
        table = Table(title=f"Pending Recruiters (showing up to {limit})")
        table.add_column("#", justify="right")
        table.add_column("Recruiter")
        table.add_column("Email")
        table.add_column("Role")
        table.add_column("Scraped At")
        for idx, row in enumerate(rows[:limit], start=1):
            table.add_row(
                str(idx),
                str(row.get("recruiter_name", ""))[:24],
                str(row.get("recruiter_email", ""))[:32],
                str(row.get("role", ""))[:24],
                str(row.get("timestamp", "")),
            )
        _CONSOLE.print(table)
    else:
        for idx, row in enumerate(rows[:limit], start=1):
            print(f"  {idx}. {row.get('recruiter_name')} <{row.get('recruiter_email')}> | {row.get('role')}")
    return rows


def run_batch_pipeline(test_mode: bool = True, global_daily_limit: int = 25) -> dict[str, dict]:
    """Run Option 8: Automated Batch Mode across all configured candidates."""
    results: dict[str, dict] = {}
    remaining_budget = global_daily_limit

    if not has_valid_session_file(SESSION_FILE):
        _print("[Batch] No active session.json found. Launching headful LinkedIn login...")
        if not setup_linkedin_session(SESSION_FILE):
            raise RuntimeError("LinkedIn authentication did not complete.")

    for cand_key, client in CLIENTS.items():
        if remaining_budget <= 0:
            _print("[Batch] Global daily outreach limit reached. Stopping.")
            break

        _print(f"\n--- Processing Candidate: {client['name']} ({cand_key}) ---")
        try:
            resolve_source_resume(client["resume_candidates"])
        except FileNotFoundError as exc:
            _print(f"[Batch] Skipping {cand_key}: {exc}")
            continue

        scrape_stats = scrape_linkedin_posts(
            candidate_key=cand_key,
            session_path=SESSION_FILE,
            csv_path=RECRUITERS_CSV,
            headless=True,
        )
        outreach_stats = send_outreach_for_candidate(
            candidate_key=cand_key,
            daily_limit=remaining_budget,
            test_mode=test_mode,
            recruiters_csv=RECRUITERS_CSV,
            history_csv=HISTORY_CSV,
        )
        dispatched = outreach_stats["sent"] + outreach_stats["dry_run"]
        remaining_budget = max(0, remaining_budget - dispatched)
        results[cand_key] = {"scrape": scrape_stats, "outreach": outreach_stats}
        _print(f"[Batch] {cand_key} summary -> scrape={scrape_stats} | outreach={outreach_stats}")

    return results


def interactive_menu() -> None:
    """Run the interactive terminal menu."""
    ensure_csv_schema(RECRUITERS_CSV, RECRUITERS_COLUMNS, RECRUITERS_DEFAULTS)
    ensure_csv_schema(HISTORY_CSV, HISTORY_COLUMNS, HISTORY_DEFAULTS)

    while True:
        _banner()
        _print(
            "\n"
            "  1. Validate System Setup & Environment\n"
            "  2. Setup / Test LinkedIn Login Session\n"
            "  3. Scrape LinkedIn Posts (Last 24h, US C2C)\n"
            "  4. Inspect Pending Recruiters & Send Outreach\n"
            "  5. Test AI Resume Customizer\n"
            "  6. Send Threaded Follow-Ups\n"
            "  7. Sync Recruiter Replies (IMAP)\n"
            "  8. Run Full Pipeline for ALL Candidates (Automated Batch Mode)\n"
            "  9. Generate Analytics Dashboard (analytics_report.html)\n"
            "  0. Exit\n"
        )
        choice = input("Choose an option: ").strip()

        try:
            if choice == "1":
                validate_environment()
            elif choice == "2":
                relogin = input("Force fresh browser login? (y/N): ").strip().lower() == "y"
                ok = setup_linkedin_session(SESSION_FILE, force_relogin=relogin)
                _print("LinkedIn session ready." if ok else "LinkedIn login failed or timed out.")
            elif choice == "3":
                cand = select_candidate()
                headless = input("Run scraper headlessly? (Y/n): ").strip().lower() != "n"
                stats = scrape_linkedin_posts(cand, session_path=SESSION_FILE, headless=headless)
                _print(f"Scrape complete: {stats}")
            elif choice == "4":
                cand = select_candidate()
                pending = inspect_pending_recruiters()
                if not pending:
                    continue
                limit_str = input("Max emails to process [default 10]: ").strip()
                limit = int(limit_str) if limit_str.isdigit() else 10
                approval = input('Type "SEND" for LIVE SMTP dispatch, or press Enter for TEST (dry-run) mode: ').strip()
                test_mode = approval != "SEND"
                stats = send_outreach_for_candidate(cand, daily_limit=limit, test_mode=test_mode)
                _print(f"Outreach summary: {stats}")
            elif choice == "5":
                cand = select_candidate()
                jd_sample = input("Paste brief JD snippet (or Enter for sample Java/C2C JD): ").strip()
                if not jd_sample:
                    jd_sample = (
                        "Looking for Senior Java Developer (C2C) in Dallas, TX with Java 17, "
                        "Spring Boot, Microservices, Kafka, AWS EKS, and PostgreSQL."
                    )
                out_path = customize_resume(
                    candidate_key=cand,
                    job_description=jd_sample,
                    role=CANDIDATE_ROLES[cand]["primary_role"],
                )
                _print(f"Customized resume generated: {Path(out_path).resolve()}")
            elif choice == "6":
                days_str = input("Follow-up target age in days [default 7]: ").strip()
                days = int(days_str) if days_str.isdigit() else 7
                exact = input("Match exact day only? (Y/n): ").strip().lower() != "n"
                approval = input('Type "SEND" for LIVE follow-ups, or press Enter for TEST mode: ').strip()
                stats = send_threaded_followups(days_ago=days, exact_day_match=exact, test_mode=(approval != "SEND"))
                _print(f"Follow-up summary: {stats}")
            elif choice == "7":
                res = check_replies()
                _print(f"IMAP reply sync complete: {res}")
            elif choice == "8":
                mode_input = input("Sending mode: (T)est or (L)ive? [T]: ").strip().lower()
                test_mode = mode_input != "l"
                if not test_mode:
                    confirm = input('Type "SEND" to confirm LIVE batch outreach: ').strip()
                    if confirm != "SEND":
                        _print("Live mode cancelled; switching to Test mode.")
                        test_mode = True
                limit_str = input("Global daily email limit [default 25]: ").strip()
                limit = int(limit_str) if limit_str.isdigit() else 25
                run_batch_pipeline(test_mode=test_mode, global_daily_limit=limit)
            elif choice == "9":
                stats = compute_pipeline_stats()
                out = export_analytics_html(DEFAULT_REPORT_PATH)
                _print(f"Analytics exported to {out.resolve()} | Sent={stats['total_sent']}, Replies={stats['total_replied']}")
            elif choice == "0":
                _print("Goodbye.")
                break
            else:
                _print("Invalid option. Please choose 0-9.")
        except Exception as exc:
            _print(f"[Error] {exc}")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="LinkedIn & Gmail C2C Recruitment Automation CLI")
    parser.add_argument("--validate", action="store_true", help="Validate environment and schemas then exit")
    parser.add_argument("--analytics", action="store_true", help="Generate analytics_report.html then exit")
    parser.add_argument("--batch", action="store_true", help="Run automated batch mode for all candidates")
    parser.add_argument("--live", action="store_true", help="Use LIVE SMTP mode with --batch (default is dry-run)")
    parser.add_argument("--limit", type=int, default=25, help="Global daily email limit for --batch")
    return parser.parse_args()


if __name__ == "__main__":
    args = parse_args()
    if args.validate:
        validate_environment()
    elif args.analytics:
        export_analytics_html(DEFAULT_REPORT_PATH)
        print(f"Generated {DEFAULT_REPORT_PATH.resolve()}")
    elif args.batch:
        run_batch_pipeline(test_mode=not args.live, global_daily_limit=args.limit)
    else:
        interactive_menu()

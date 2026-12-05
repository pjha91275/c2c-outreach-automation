"""Pipeline analytics calculator and dark-themed HTML dashboard exporter."""

from __future__ import annotations

import html
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from db_manager import HISTORY_CSV, RECRUITERS_CSV, load_history, load_recruiters, now_iso

DEFAULT_REPORT_PATH = Path("analytics_report.html")


def compute_pipeline_stats(
    recruiters_csv: str | Path = RECRUITERS_CSV,
    history_csv: str | Path = HISTORY_CSV,
) -> dict[str, Any]:
    """Aggregate scraping, outreach, follow-up, and reply metrics from CSV databases."""
    recruiters = load_recruiters(recruiters_csv)
    history = load_history(history_csv)

    recruiter_status_counts = Counter(
        str(r.get("email_sent_status", "pending")).strip().lower() for r in recruiters
    )

    sent_records = [h for h in history if str(h.get("email_sent_status", "")).strip().lower() == "sent"]
    failed_records = [h for h in history if str(h.get("email_sent_status", "")).strip().lower() == "failed"]
    replied_records = [h for h in sent_records if int(h.get("replied", 0) or 0) == 1]
    total_followups = sum(int(h.get("followup_count", 0) or 0) for h in sent_records)

    total_sent = len(sent_records)
    total_replied = len(replied_records)
    reply_rate = round((total_replied / total_sent) * 100.0, 2) if total_sent > 0 else 0.0

    by_candidate: dict[str, dict[str, int]] = defaultdict(lambda: {"sent": 0, "replied": 0, "followups": 0})
    by_role: dict[str, dict[str, int]] = defaultdict(lambda: {"scraped": 0, "sent": 0, "replied": 0})

    for r in recruiters:
        role = str(r.get("role", "Unknown")).strip() or "Unknown"
        by_role[role]["scraped"] += 1

    for h in sent_records:
        cand = str(h.get("candidate", "Unknown")).strip() or "Unknown"
        role = str(h.get("role", "Unknown")).strip() or "Unknown"
        by_candidate[cand]["sent"] += 1
        by_candidate[cand]["followups"] += int(h.get("followup_count", 0) or 0)
        by_role[role]["sent"] += 1
        if int(h.get("replied", 0) or 0) == 1:
            by_candidate[cand]["replied"] += 1
            by_role[role]["replied"] += 1

    recent_outreach = sorted(
        history,
        key=lambda x: str(x.get("timestamp", "")),
        reverse=True,
    )[:25]

    return {
        "generated_at": now_iso(),
        "total_scraped": len(recruiters),
        "pending_count": recruiter_status_counts.get("pending", 0),
        "mismatched_count": recruiter_status_counts.get("mismatched_role", 0),
        "total_sent": total_sent,
        "total_failed": len(failed_records),
        "total_replied": total_replied,
        "total_followups": total_followups,
        "reply_rate": reply_rate,
        "by_candidate": dict(by_candidate),
        "by_role": dict(by_role),
        "recent_outreach": recent_outreach,
    }


def export_analytics_html(
    output_path: str | Path = DEFAULT_REPORT_PATH,
    recruiters_csv: str | Path = RECRUITERS_CSV,
    history_csv: str | Path = HISTORY_CSV,
) -> Path:
    """Render and save a dark-themed HTML analytics dashboard."""
    stats = compute_pipeline_stats(recruiters_csv=recruiters_csv, history_csv=history_csv)
    out = Path(output_path)

    candidate_rows = ""
    for cand, m in stats["by_candidate"].items():
        rate = round((m["replied"] / m["sent"]) * 100.0, 1) if m["sent"] else 0.0
        candidate_rows += (
            f"<tr><td>{html.escape(cand)}</td><td>{m['sent']}</td>"
            f"<td>{m['followups']}</td><td>{m['replied']}</td><td>{rate}%</td></tr>\n"
        )
    if not candidate_rows:
        candidate_rows = '<tr><td colspan="5" class="muted">No outreach records yet.</td></tr>'

    role_rows = ""
    for role, m in stats["by_role"].items():
        rate = round((m["replied"] / m["sent"]) * 100.0, 1) if m["sent"] else 0.0
        role_rows += (
            f"<tr><td>{html.escape(role)}</td><td>{m['scraped']}</td>"
            f"<td>{m['sent']}</td><td>{m['replied']}</td><td>{rate}%</td></tr>\n"
        )
    if not role_rows:
        role_rows = '<tr><td colspan="5" class="muted">No scraped roles yet.</td></tr>'

    activity_rows = ""
    for item in stats["recent_outreach"]:
        status = str(item.get("email_sent_status", "")).lower()
        replied_badge = '<span class="badge ok">Replied</span>' if int(item.get("replied", 0) or 0) == 1 else '<span class="badge neutral">Pending</span>'
        status_badge = f'<span class="badge {"ok" if status == "sent" else "err"}">{html.escape(status.upper())}</span>'
        activity_rows += (
            f"<tr>"
            f"<td>{html.escape(str(item.get('timestamp', '')))}</td>"
            f"<td>{html.escape(str(item.get('candidate', '')))}</td>"
            f"<td>{html.escape(str(item.get('recruiter_name', '')))}</td>"
            f"<td>{html.escape(str(item.get('recruiter_email', '')))}</td>"
            f"<td>{html.escape(str(item.get('role', '')))}</td>"
            f"<td>{status_badge}</td>"
            f"<td>{int(item.get('followup_count', 0) or 0)}</td>"
            f"<td>{replied_badge}</td>"
            f"</tr>\n"
        )
    if not activity_rows:
        activity_rows = '<tr><td colspan="8" class="muted">No outreach emails dispatched yet.</td></tr>'

    html_doc = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>C2C Recruitment &amp; Outreach Analytics</title>
  <style>
    :root {{
      --bg: #0b1020;
      --card: #121a2e;
      --border: #223055;
      --text: #e6ecf8;
      --muted: #8ea0c6;
      --accent: #38bdf8;
      --green: #22c55e;
      --amber: #f59e0b;
      --red: #ef4444;
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0; padding: 32px;
      background: radial-gradient(circle at top right, #162344, var(--bg) 60%);
      color: var(--text);
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    }}
    .container {{ max-width: 1200px; margin: 0 auto; }}
    header {{
      display: flex; justify-content: space-between; align-items: baseline;
      border-bottom: 1px solid var(--border); padding-bottom: 16px; margin-bottom: 24px;
    }}
    h1 {{ margin: 0; font-size: 1.65rem; letter-spacing: -0.02em; }}
    .meta {{ color: var(--muted); font-size: 0.9rem; }}
    .grid {{
      display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
      gap: 16px; margin-bottom: 28px;
    }}
    .kpi {{
      background: var(--card); border: 1px solid var(--border); border-radius: 12px;
      padding: 18px; box-shadow: 0 8px 24px rgba(0, 0, 0, 0.25);
    }}
    .kpi .label {{ color: var(--muted); font-size: 0.8rem; text-transform: uppercase; letter-spacing: 0.06em; }}
    .kpi .value {{ font-size: 1.9rem; font-weight: 700; margin-top: 6px; color: var(--accent); }}
    .kpi.green .value {{ color: var(--green); }}
    .kpi.amber .value {{ color: var(--amber); }}
    .kpi.red .value {{ color: var(--red); }}
    .panel {{
      background: var(--card); border: 1px solid var(--border); border-radius: 12px;
      padding: 20px; margin-bottom: 24px;
    }}
    .panel h2 {{ margin: 0 0 14px 0; font-size: 1.1rem; color: var(--text); }}
    table {{ width: 100%; border-collapse: collapse; font-size: 0.9rem; }}
    th, td {{ text-align: left; padding: 10px 12px; border-bottom: 1px solid var(--border); }}
    th {{ color: var(--muted); font-weight: 600; font-size: 0.8rem; text-transform: uppercase; }}
    tr:hover td {{ background: rgba(56, 189, 248, 0.04); }}
    .muted {{ color: var(--muted); text-align: center; padding: 18px; }}
    .badge {{
      display: inline-block; padding: 3px 8px; border-radius: 999px;
      font-size: 0.75rem; font-weight: 600;
    }}
    .badge.ok {{ background: rgba(34, 197, 94, 0.16); color: #4ade80; }}
    .badge.err {{ background: rgba(239, 68, 68, 0.16); color: #f87171; }}
    .badge.neutral {{ background: rgba(142, 160, 198, 0.14); color: var(--muted); }}
  </style>
</head>
<body>
  <div class="container">
    <header>
      <h1>C2C Recruitment &amp; Outreach Analytics</h1>
      <div class="meta">Generated: {html.escape(stats['generated_at'])}</div>
    </header>

    <section class="grid">
      <div class="kpi"><div class="label">Posts Scraped</div><div class="value">{stats['total_scraped']}</div></div>
      <div class="kpi amber"><div class="label">Pending Outreach</div><div class="value">{stats['pending_count']}</div></div>
      <div class="kpi green"><div class="label">Emails Sent</div><div class="value">{stats['total_sent']}</div></div>
      <div class="kpi"><div class="label">Follow-Ups Sent</div><div class="value">{stats['total_followups']}</div></div>
      <div class="kpi green"><div class="label">Replies Detected</div><div class="value">{stats['total_replied']}</div></div>
      <div class="kpi"><div class="label">Reply Rate</div><div class="value">{stats['reply_rate']}%</div></div>
      <div class="kpi red"><div class="label">Failed / Mismatched</div><div class="value">{stats['total_failed']} / {stats['mismatched_count']}</div></div>
    </section>

    <section class="panel">
      <h2>Candidate Performance</h2>
      <table>
        <thead><tr><th>Candidate</th><th>Sent</th><th>Follow-Ups</th><th>Replies</th><th>Reply Rate</th></tr></thead>
        <tbody>{candidate_rows}</tbody>
      </table>
    </section>

    <section class="panel">
      <h2>Role Breakdown</h2>
      <table>
        <thead><tr><th>Role</th><th>Scraped</th><th>Sent</th><th>Replies</th><th>Reply Rate</th></tr></thead>
        <tbody>{role_rows}</tbody>
      </table>
    </section>

    <section class="panel">
      <h2>Recent Outreach Activity</h2>
      <table>
        <thead><tr><th>Timestamp</th><th>Candidate</th><th>Recruiter</th><th>Email</th><th>Role</th><th>Status</th><th>Follow-Ups</th><th>Reply</th></tr></thead>
        <tbody>{activity_rows}</tbody>
      </table>
    </section>
  </div>
</body>
</html>
"""
    out.write_text(html_doc, encoding="utf-8")
    return out

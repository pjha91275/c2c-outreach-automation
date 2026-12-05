# C2C Recruitment & Outreach Automation System

Automated LinkedIn C2C job scraping, AI-tailored resume customization, Gmail SMTP cold outreach, threaded follow-ups, IMAP reply syncing, and dark-themed HTML analytics reporting.

## Features

- **Automated LinkedIn Login (`linkedin_login.py`)**: Headful Playwright login with `.env` credential autofill, manual 2FA/checkpoint support, and persistent `session.json` cookies.
- **Targeted C2C Scraper (`linkedin_scraper.py`)**:
  - Searches US-based posts from the **last 24 hours** sorted by date (`geoUrn=103644278`).
  - Default exclusion query syntax: `<Role> C2C -Bench -Sales -W2 -Full-Time -Hotlist -fulltime -"available consultants"`.
  - Three-Dots Clipboard Interceptor for clean LinkedIn post URLs.
  - Strict filtering for US locations (`is_usa_job`), bench marketer exclusions, and engineering domain mismatches (`matches_strict_filter`).
- **AI Resume Customizer (`resume_customizer.py`, `safi_customizer.py`, `tanuja_customizer.py`)**:
  - Converts PDF templates via `pdf2docx` or parses DOCX templates directly.
  - Tailors summary, skills, and project bullets using **Gemini** (primary) with **Groq** and **OpenRouter** fallbacks.
  - Preserves original XML run styles (fonts, sizes, colors, bold/italic) and compiles to PDF via `docx2pdf` guarded by a thread/process-safe file mutex (`lock_util.py`).
- **Gmail Outreach & Follow-Ups (`gmail_sender.py`, `followup_sender.py`)**:
  - Dynamic JD keyword hooking (65+ tech keywords).
  - De-duplication against `email_sent_history.csv`.
  - SMTP port `587` STARTTLS with `465` SSL fallback, 3-second anti-throttling delay, and sanitized timestamped attachments.
  - Threaded follow-ups using `In-Reply-To`, `References`, and `Re:` subject linkage.
- **IMAP Reply Sync & Analytics (`imap_reply_detector.py`, `analytics.py`)**:
  - Batch header scanning (`imap.gmail.com:993`) marking `replied=1` in `email_sent_history.csv`.
  - Exports dark-themed `analytics_report.html`.

## Setup

1. **Install dependencies** (Python 3.10+ on Windows with MS Word installed for `docx2pdf`):
   ```powershell
   pip install -r requirements.txt
   playwright install
   ```
2. **Configure environment variables**:
   Copy `.env.example` to `.env` and fill in your LinkedIn credentials, Gmail App Password, and AI API keys (`GEMINI_API_KEY`, `OPENROUTER_API_KEY`, `GROQ_API_KEY`).
3. **Run the interactive CLI**:
   ```powershell
   python main.py
   ```
   - Use **Option 1** to validate setup.
   - Use **Option 2** to authenticate LinkedIn and save `session.json`.
   - Use **Option 8** for Automated Batch Mode across all candidates in `client_config.py`.

"""Unit and integration tests for the C2C Recruitment & Outreach Automation pipeline."""

from __future__ import annotations

import csv
import email
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from docx import Document

import analytics
import db_manager
import followup_sender
import gmail_sender
import imap_reply_detector
import linkedin_login
import linkedin_scraper
import lock_util
import resume_customizer


class TestDatabaseManager(unittest.TestCase):
    def test_schema_creation_and_migration(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            rec_csv = Path(tmp) / "recruiters.csv"
            # Write legacy CSV missing columns
            with open(rec_csv, "w", newline="", encoding="utf-8") as fh:
                writer = csv.writer(fh)
                writer.writerow(["recruiter_email", "role"])
                writer.writerow(["alice@recruiting.com", "Java Developer"])

            rows = db_manager.load_recruiters(rec_csv)
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["recruiter_email"], "alice@recruiting.com")
            self.assertEqual(rows[0]["email_sent_status"], "pending")

            # Verify migrated headers
            with open(rec_csv, "r", encoding="utf-8") as fh:
                headers = next(csv.reader(fh))
            self.assertEqual(headers, db_manager.RECRUITERS_COLUMNS)

    def test_upsert_and_history_dedup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            rec_csv = Path(tmp) / "recruiters.csv"
            hist_csv = Path(tmp) / "history.csv"

            added, updated = db_manager.upsert_recruiters(
                [
                    {
                        "recruiter_name": "Bob Smith",
                        "recruiter_email": "BOB@Agency.com",
                        "role": "Java Developer",
                        "post_url": "https://www.linkedin.com/feed/update/urn:li:activity:123/",
                        "job_description": "Java Spring Boot C2C in Dallas, TX",
                    }
                ],
                csv_path=rec_csv,
            )
            self.assertEqual((added, updated), (1, 0))
            self.assertFalse(db_manager.is_already_contacted("bob@agency.com", "Safi Mohammed", hist_csv))

            db_manager.record_email_sent(
                {
                    "recruiter_name": "Bob Smith",
                    "recruiter_email": "bob@agency.com",
                    "role": "Java Developer",
                    "candidate": "Safi Mohammed",
                    "email_sent_status": "sent",
                    "message_id": "<abc123@gmail.com>",
                },
                csv_path=hist_csv,
            )
            self.assertTrue(db_manager.is_already_contacted("bob@agency.com", "Safi Mohammed", hist_csv))
            self.assertFalse(db_manager.is_already_contacted("bob@agency.com", "Jane Doe", hist_csv))


class TestLinkedInScraperFilters(unittest.TestCase):
    def test_search_query_and_url_builder(self) -> None:
        q = linkedin_scraper.build_search_query("Java Developer")
        for token in ('"Java Developer"', "AND", "C2C", "NOT Bench", "NOT Sales", "NOT W2", 'NOT "Full Time"', "NOT Hotlist"):
            self.assertIn(token, q)
        url = linkedin_scraper.build_search_url(q)
        self.assertIn("datePosted=%22past-24h%22", url)
        self.assertIn("sortBy=%22date_posted%22", url)
        self.assertNotIn("geoUrn", url)

        url_with_geo = linkedin_scraper.build_search_url(q, geo_urn="103644278")
        self.assertIn("urn%3Ali%3Afsd_geo%3A103644278", url_with_geo)

    def test_email_and_recruiter_name_extraction(self) -> None:
        html_snippet = """
        <div>
          <a href="https://www.linkedin.com/in/priya-sharma-tech/">Priya Sharma • 2nd</a>
          <p>Urgent Java Developer C2C in Austin, TX. Send resume to <a href="mailto:Priya.Sharma@usstaffing.com">email</a> or backup@usstaffing.com</p>
        </div>
        """
        emails = linkedin_scraper.extract_emails_from_html_and_text(raw_html=html_snippet)
        self.assertEqual(emails, ["priya.sharma@usstaffing.com", "backup@usstaffing.com"])
        name = linkedin_scraper.extract_recruiter_name_from_card_html(html_snippet)
        self.assertEqual(name, "Priya Sharma")

    def test_strict_usa_and_domain_filters(self) -> None:
        us_java_post = "Hiring: Senior Java Developer (C2C)\nLocation: Dallas, TX\nTech: Java 17, Spring Boot, AWS."
        ok, reason = linkedin_scraper.matches_strict_filter(
            us_java_post, allowed_domains=["java", "spring"], primary_role="Java Developer"
        )
        self.assertTrue(ok)
        self.assertEqual(reason, "ok")

        india_post = "Hiring Java Developer in Pune, India. Send CV."
        ok, reason = linkedin_scraper.matches_strict_filter(india_post, allowed_domains=["java"])
        self.assertFalse(ok)
        self.assertEqual(reason, "non_usa")

        bench_post = "Candidate available on my bench for Java Developer C2C roles in Austin, TX."
        ok, reason = linkedin_scraper.matches_strict_filter(bench_post, allowed_domains=["java"])
        self.assertFalse(ok)
        self.assertEqual(reason, "bench_or_excluded")

        qa_post = "Role: Senior QA Automation Engineer (SDET)\nLocation: Chicago, IL\nJava Selenium."
        ok, reason = linkedin_scraper.matches_strict_filter(qa_post, allowed_domains=["java", "spring"])
        self.assertFalse(ok)
        self.assertEqual(reason, "mismatched_role")


class TestResumeCustomizer(unittest.TestCase):
    def test_style_preserving_docx_customization(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            src_docx = PROJECT_ROOT / "clients" / "safi_java_resume.docx"
            self.assertTrue(src_docx.exists())

            jd = "Need Senior Java Developer with Java 17, Spring Boot, Kafka, Kubernetes, and PostgreSQL in Dallas, TX."
            out_path = resume_customizer.customize_resume_document(
                source_resume=src_docx,
                job_description=jd,
                candidate_name="Safi Mohammed",
                role="Java Developer",
                output_dir=tmp,
                convert_to_pdf=False,
            )
            self.assertTrue(out_path.exists())
            doc = Document(str(out_path))
            full_text = "\n".join(p.text for p in doc.paragraphs)
            self.assertIn("Java", full_text)
            self.assertIn("Spring Boot", full_text)

    def test_file_mutex_lock(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            lock_file = Path(tmp) / "com.lock"
            with lock_util.word_com_lock(lock_file):
                self.assertTrue(lock_file.exists())


class TestGmailFollowupImapAnalytics(unittest.TestCase):
    def test_dynamic_hook_and_mime_composition(self) -> None:
        jd = "Looking for Java, Spring Boot, Kafka, and PostgreSQL experience."
        hook = gmail_sender.build_dynamic_hook(jd, "Java Developer")
        self.assertIn("Java", hook)
        self.assertIn("Spring Boot", hook)
        self.assertIn("Kafka", hook)

        src_docx = PROJECT_ROOT / "clients" / "safi_java_resume.docx"
        msg, msg_id, recipients = gmail_sender.build_mime_message(
            sender_email="sender@gmail.com",
            to_email="recruiter@agency.com",
            subject="C2C Submission | Java Developer",
            body_text="Hello",
            attachment_path=src_docx,
            attachment_filename="Safi_Resume_123.docx",
            cc_emails=["cc@example.com"],
            bcc_emails=["bcc@example.com"],
        )
        self.assertTrue(msg_id.startswith("<"))
        self.assertEqual(recipients, ["recruiter@agency.com", "cc@example.com", "bcc@example.com"])
        attachments = list(msg.iter_attachments())
        self.assertEqual(len(attachments), 1)
        self.assertEqual(attachments[0].get_filename(), "Safi_Resume_123.docx")

    def test_dry_run_outreach_and_followup_eligibility(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            rec_csv = Path(tmp) / "recruiters.csv"
            hist_csv = Path(tmp) / "history.csv"

            db_manager.upsert_recruiters(
                [
                    {
                        "recruiter_name": "Jane Recruiter",
                        "recruiter_email": "jane@staffing.com",
                        "role": "Java Developer",
                        "post_url": "https://www.linkedin.com/feed/update/urn:li:activity:999/",
                        "job_description": "Java 17, Spring Boot, AWS, Kafka C2C role in Dallas, TX.",
                        "email_sent_status": "pending",
                    }
                ],
                csv_path=rec_csv,
            )

            with patch.object(gmail_sender, "customize_resume", return_value=PROJECT_ROOT / "clients" / "safi_java_resume.docx"):
                res = gmail_sender.send_outreach_for_candidate(
                    "safi",
                    daily_limit=5,
                    test_mode=True,
                    recruiters_csv=rec_csv,
                    history_csv=hist_csv,
                    sleep_seconds=0,
                    convert_to_pdf=False,
                )
            self.assertEqual(res["dry_run"], 1)
            self.assertEqual(res["failed"], 0)

            seven_days_ago = (datetime.now() - timedelta(days=7)).strftime("%Y-%m-%d %H:%M:%S")
            db_manager.record_email_sent(
                {
                    "recruiter_name": "Jane Recruiter",
                    "recruiter_email": "jane@staffing.com",
                    "role": "Java Developer",
                    "candidate": "Safi Mohammed",
                    "email_sent_status": "sent",
                    "timestamp": seven_days_ago,
                    "subject": "C2C Submission | Java Developer",
                    "message_id": "<orig123@gmail.com>",
                    "followup_count": 0,
                    "replied": 0,
                },
                csv_path=hist_csv,
            )

            fu_res = followup_sender.send_threaded_followups(
                days_ago=7,
                exact_day_match=True,
                test_mode=True,
                history_csv=hist_csv,
                sleep_seconds=0,
            )
            self.assertEqual(fu_res["eligible"], 1)
            self.assertEqual(fu_res["dry_run"], 1)

    def test_imap_header_parsing_and_analytics_export(self) -> None:
        raw_hdr = b"From: Jane Recruiter <JANE@staffing.com>\r\nSubject: Re: Java Role\r\n\r\n"
        senders = imap_reply_detector.extract_sender_emails_from_headers([raw_hdr])
        self.assertEqual(senders, {"jane@staffing.com"})

        with tempfile.TemporaryDirectory() as tmp:
            rec_csv = Path(tmp) / "recruiters.csv"
            hist_csv = Path(tmp) / "history.csv"
            html_out = Path(tmp) / "analytics_report.html"

            db_manager.upsert_recruiters(
                [{"recruiter_name": "Jane", "recruiter_email": "jane@staffing.com", "role": "Java Developer", "job_description": "Dallas, TX"}],
                csv_path=rec_csv,
            )
            db_manager.record_email_sent(
                {
                    "recruiter_name": "Jane",
                    "recruiter_email": "jane@staffing.com",
                    "role": "Java Developer",
                    "candidate": "Safi Mohammed",
                    "email_sent_status": "sent",
                    "message_id": "<m1@gmail.com>",
                },
                csv_path=hist_csv,
            )
            marked = db_manager.mark_replied_by_emails(senders, csv_path=hist_csv)
            self.assertEqual(marked, 1)

            report_path = analytics.export_analytics_html(html_out, recruiters_csv=rec_csv, history_csv=hist_csv)
            self.assertTrue(report_path.exists())
            content = report_path.read_text(encoding="utf-8")
            self.assertIn("100.0%", content)
            self.assertIn("Safi Mohammed", content)


class TestLinkedInLoginDetection(unittest.TestCase):
    def test_is_logged_in_url_and_cookie_detection(self) -> None:
        class FakeLocator:
            @property
            def first(self):
                return self

            def count(self):
                return 0

            def is_visible(self):
                return False

        class FakePage:
            def __init__(self, url: str) -> None:
                self.url = url

            def locator(self, _sel: str):
                return FakeLocator()

        class FakeContext:
            def __init__(self, cookies: list[dict]) -> None:
                self._cookies = cookies

            def cookies(self, _urls=None):
                return self._cookies

        # Login / checkpoint URLs must never count as logged in even with cookies
        self.assertFalse(linkedin_login.is_logged_in(FakePage("https://www.linkedin.com/login")))
        self.assertFalse(
            linkedin_login.is_logged_in(
                FakePage("https://www.linkedin.com/checkpoint/challenge/123"),
                context=FakeContext([{"name": "li_at", "value": "token"}]),
            )
        )
        # Feed URL or li_at cookie on non-login LinkedIn URL must detect login
        self.assertTrue(linkedin_login.is_logged_in(FakePage("https://www.linkedin.com/feed/")))
        self.assertTrue(
            linkedin_login.is_logged_in(
                FakePage("https://www.linkedin.com/preload/"),
                context=FakeContext([{"name": "li_at", "value": "valid_session_cookie"}]),
            )
        )

    def test_fill_first_visible_skips_hidden_and_handles_force_fill(self) -> None:
        class FakeInput:
            def __init__(self, visible: bool, require_force: bool = False) -> None:
                self._visible = visible
                self._require_force = require_force
                self.value = ""

            def is_visible(self) -> bool:
                return self._visible

            def fill(self, val: str, timeout: int = 3000, force: bool = False) -> None:
                if self._require_force and not force:
                    raise RuntimeError("label intercepted pointer events")
                self.value = val

            def input_value(self, timeout: int = 1000) -> str:
                return self.value

        class FakeLocatorList:
            def __init__(self, items: list[FakeInput]) -> None:
                self._items = items

            def count(self) -> int:
                return len(self._items)

            def nth(self, idx: int) -> FakeInput:
                return self._items[idx]

        hidden = FakeInput(visible=False)
        visible_intercepted = FakeInput(visible=True, require_force=True)

        class FakePageWithInputs:
            frames = []

            def locator(self, sel: str):
                if sel == "#username":
                    return FakeLocatorList([hidden, visible_intercepted])
                return FakeLocatorList([])

            def wait_for_timeout(self, _ms: int) -> None:
                pass

        ok = linkedin_login._fill_first_visible(FakePageWithInputs(), ["#username"], "user@test.com", timeout_ms=1000)
        self.assertTrue(ok)
        self.assertEqual(visible_intercepted.value, "user@test.com")
        self.assertEqual(hidden.value, "")

    def test_click_login_submit_skips_microsoft_sso_button(self) -> None:
        class FakeButton:
            def __init__(self, text: str, aria_label: str = "") -> None:
                self._text = text
                self._aria = aria_label
                self.clicked = False

            def is_visible(self) -> bool:
                return True

            def inner_text(self, timeout: int = 500) -> str:
                return self._text

            def get_attribute(self, name: str) -> str:
                if name == "aria-label":
                    return self._aria
                return ""

            def click(self, timeout: int = 4000) -> None:
                self.clicked = True

        class FakeBtnList:
            def __init__(self, items: list[FakeButton]) -> None:
                self._items = items

            def count(self) -> int:
                return len(self._items)

            def nth(self, idx: int) -> FakeButton:
                return self._items[idx]

        ms_btn = FakeButton("Sign in with Microsoft", aria_label="Sign in with Microsoft")
        google_btn = FakeButton("Continue with Google")
        real_btn = FakeButton("Sign in", aria_label="Sign in")

        class FakeLoginPage:
            frames = []

            def locator(self, _sel: str):
                return FakeBtnList([ms_btn, google_btn, real_btn])

        clicked = linkedin_login._click_login_submit(FakeLoginPage())
        self.assertTrue(clicked)
        self.assertFalse(ms_btn.clicked)
        self.assertFalse(google_btn.clicked)
        self.assertTrue(real_btn.clicked)


if __name__ == "__main__":
    unittest.main()

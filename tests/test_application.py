import json
import os
import smtplib
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

from typer.testing import CliRunner

import emailer
import main
from collector_common import Batch, SourceError
from job_queue import Queue
from resume import load_resume
from test_queue import ingest, row


class Applications(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.db = self.root / "jobs.db"
        self.log = self.root / "log.jsonl"
        self.runner = CliRunner()
        for p in [patch.dict(os.environ, {"JOB_APPLY_DB": str(self.db), "GMAIL_ADDRESS": "", "GMAIL_APP_PASSWORD": "",
                                          "LLM_API_KEY": ""}), patch("main.LOG_PATH", self.log)]:
            p.start()
            self.addCleanup(p.stop)
        self.gen = self.mock("main.generate")
        self.gen.return_value = {"subject": "Model subject", "cover_letter": "[bold]French fixture[/bold]",
                                 "matched_repos": [], "notes": "fixture"}
        self.gh = self.mock("main.fetch_repos")
        self.smtp = self.mock("emailer.smtplib.SMTP")

    def mock(self, target):
        p = patch(target)
        self.addCleanup(p.stop)
        return p.start()

    def invoke(self, args, input="", code=0):
        res = self.runner.invoke(main.app, args, input=input)
        self.assertEqual(res.exit_code, code, f"{res.exception!r}\n{res.output}")
        return res.output

    def seed(self, **kwargs):
        data = dict(content="Full description", level="description", company="Example [bold]", title="Stage data")
        with Queue(self.db) as queue:
            ingest(queue, row(**(data | kwargs)), now=datetime.now(UTC))

    def state(self):
        with Queue(self.db) as queue:
            return queue.details(1)[0]["status"]

    def configure(self):
        env = patch.dict(os.environ, {"GMAIL_ADDRESS": "sender@example.invalid", "GMAIL_APP_PASSWORD": "fixture"})
        env.start()
        self.addCleanup(env.stop)

    def test_help_offline_commands_and_mock_collection(self):
        for args in ([], ["collect"], ["jobs"], ["jobs", "list"], ["jobs", "show"], ["apply"], ["jobs", "resolve-send"]):
            self.assertIn("Usage:", self.invoke([*args, "--help"]))
        with patch("collectors.collect_source", return_value=Batch("indeed", [row(source="indeed", title="[red]PFE")])):
            self.assertIn("ok", self.invoke(["collect", "--source", "indeed"]))
        self.assertIn("[red]PFE", self.invoke(["jobs", "list"]))
        self.assertIn("Publication date unknown", self.invoke(["jobs", "list", "--days", "1"]))
        self.assertIn("Original:", self.invoke(["jobs", "show", "1"]))
        self.assertIn("Unknown opportunity ID", self.invoke(["jobs", "show", "999"], code=1))
        self.assertIn("Unknown source", self.invoke(["collect", "--source", "unknown"], code=2))
        self.assertIn("No matching", self.invoke(["jobs", "list", "--status", "sent"]))
        self.gh.assert_not_called()
        self.gen.assert_not_called()
        self.smtp.assert_not_called()

    def test_role_selection_before_generation(self):
        for i, (title, filename) in enumerate([("data junior", "CV2.pdf"), ("frontend", "CV3.pdf"),
                                               ("data software", "CV1.pdf"), ("intern", "CV1.pdf")], start=1):
            with self.subTest(title=title):
                self.seed(key=str(i), title=title)
                out = self.invoke(["apply", str(i)])
                self.assertIn(filename, out)
                self.assertIn("unspecified", out)
                self.assertIn("[bold]French fixture[/bold]", out)
                self.assertEqual(self.gen.call_args.args[1], load_resume(main.CV_DIR / filename).text)
                self.assertIn("Example [bold]", self.gen.call_args.args[0])
        self.assertFalse(self.log.exists())
        self.smtp.assert_not_called()

    def test_collected_override_snapshot_and_claim(self):
        self.configure()
        self.seed()
        override = self.root / "explicit.pdf"
        snapshot = load_resume(main.CV_DIR / "CV3.pdf")
        override.write_bytes(snapshot.data)
        def generate(*args, **kwargs):
            self.assertEqual(args[1], snapshot.text)
            override.write_bytes(b"replaced during review")
            return self.gen.return_value
        self.gen.side_effect = generate
        conn = self.smtp.return_value
        conn.send_message.side_effect = lambda msg: self.assertEqual(self.state(), "sending")
        out = self.invoke(["apply", "1", "--resume", str(override), "--subject", "[red]My subject", "--send"],
                          "recruiter@example.invalid\ny\n")
        self.assertIn(str(override), out)
        self.assertIn("[red]My subject", out)
        msg = conn.send_message.call_args.args[0]
        attachment, = msg.iter_attachments()
        self.assertEqual(attachment.get_payload(decode=True), snapshot.data)
        self.assertEqual(attachment.get_filename(), "explicit.pdf")
        self.assertEqual(msg["Subject"], "[red]My subject")
        self.assertEqual(msg.get_body().get_content().strip(), self.gen.return_value["cover_letter"])
        self.assertEqual(self.state(), "sent")
        entry = json.loads(self.log.read_text())
        self.assertEqual(entry["opportunity_id"], 1)
        self.assertIn("linkedin.com", entry["source_url"])
        self.assertIn("is sent", self.invoke(["apply", "1", "--send"], code=1))
        self.assertEqual(conn.send_message.call_count, 1)

    def test_legacy_paste_and_flags(self):
        self.configure()
        with patch("main._read_paste", return_value="Junior DevOps\nContact hr@example.invalid"):
            self.assertIn("CV3.pdf", self.invoke(["--dry-run"], "text\n\n"))
            self.smtp.assert_not_called()
            self.invoke(["-y", "--subject", "Exact", "--resume", str(main.CV_DIR / "CV2.pdf")], "text\n\n")
        msg = self.smtp.return_value.send_message.call_args.args[0]
        self.assertEqual(msg["Subject"], "Exact")
        self.assertEqual(next(msg.iter_attachments()).get_filename(), "CV2.pdf")
        self.assertNotIn("opportunity_id", json.loads(self.log.read_text()))

    def test_detail_failure_manual_paste(self):
        self.seed(level="card", content="", title="Frontend junior")
        with patch("collectors.enrich_job", side_effect=SourceError("LinkedIn login or challenge", True)), patch(
                "main._read_paste", return_value="Complete supplied description"):
            out = self.invoke(["apply", "1"], "y\n")
        self.assertIn("LinkedIn detail unavailable", out)
        self.assertIn("Complete supplied description", self.gen.call_args.args[0])
        self.assertNotIn("login or challenge", self.gen.call_args.args[0])
        self.assertEqual(self.state(), "pending")

    def test_textless_pdf_and_python_fallback(self):
        from pypdf import PdfWriter
        blank = self.root / "blank.pdf"
        writer = PdfWriter()
        writer.add_blank_page(width=100, height=100)
        writer.write(blank)
        with patch("resume.shutil.which", return_value=None):
            with self.assertRaisesRegex(ValueError, "No extractable"):
                load_resume(blank)
            loaded = load_resume(main.CV_DIR / "CV1.pdf")
            self.assertTrue(loaded.text)
            self.assertEqual(loaded.data, loaded.path.read_bytes())

    def test_bad_attachments_before_external_calls(self):
        self.seed()
        bad = self.root / "bad.pdf"
        self.invoke(["apply", "1", "--resume", str(bad)], code=1)
        bad.write_bytes(b"malformed file")
        self.invoke(["apply", "1", "--resume", str(bad)], code=1)
        self.gh.assert_not_called()
        self.gen.assert_not_called()
        with self.assertRaises(ValueError):
            emailer.build_message("a@example.invalid", "Test", "Test", bad, b"", "b@example.invalid")
        self.smtp.assert_not_called()

    def test_cancel_missing_credentials_and_excerpt(self):
        self.seed(source="linkedin-posts", level="snippet", apply_url="https://example.org/jobs/42")
        self.assertIn("Only a snippet", self.invoke(["apply", "1"], "n\ny\n"))
        out = self.invoke(["apply", "1", "--send"], "n\ny\nrecipient@example.invalid\nn\n")
        self.assertIn("Cancelled", out)
        self.assertIn("Set GMAIL_ADDRESS", self.invoke(["apply", "1", "--send"],
                                                     "n\ny\nrecipient@example.invalid\ny\n", 1))
        self.assertEqual(self.state(), "pending")
        self.smtp.assert_not_called()

    def test_send_recovery_and_reconciliation(self):
        self.configure()
        self.seed()
        args, answers = ["apply", "1", "--send"], "recruiter@example.invalid\ny\n"
        conn = self.smtp.return_value
        conn.login.side_effect = smtplib.SMTPAuthenticationError(535, b"fixture")
        self.assertIn("before delivery", self.invoke(args, answers, 1))
        self.assertEqual(self.state(), "pending")
        conn.login.side_effect = None
        conn.send_message.side_effect = smtplib.SMTPServerDisconnected()
        self.assertIn("uncertain", self.invoke(args, answers, 1))
        self.assertEqual(self.state(), "sending")
        self.assertIn("is sending", self.invoke(args, code=1))
        self.invoke(["jobs", "resolve-send", "1", "--as", "pending"])
        self.assertEqual(self.state(), "pending")
        self.invoke(args, answers, 1)
        self.invoke(["jobs", "resolve-send", "1", "--as", "sent"])
        self.assertEqual(self.state(), "sent")

    def test_post_acceptance_failures(self):
        import sqlite3
        self.configure()
        self.seed()
        transition = Queue.transition
        def fail_update(queue, job_id, old, new):
            if new == "sent":
                raise sqlite3.OperationalError()
            transition(queue, job_id, old, new)
        args, answers = ["apply", "1", "--send"], "recruiter@example.invalid\ny\n"
        with patch.object(Queue, "transition", fail_update):
            self.assertIn("Gmail accepted", self.invoke(args, answers, 1))
        self.assertEqual(self.state(), "sending")
        self.invoke(["jobs", "resolve-send", "1", "--as", "pending"])
        with patch("main.LOG_PATH", self.root):
            self.assertIn("application log failed", self.invoke(args, answers, 1))
        self.assertEqual(self.state(), "sent")

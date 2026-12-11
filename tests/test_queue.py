import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from threading import Barrier
from unittest.mock import patch

from collector_common import Batch
from collectors import collect_all
from job_queue import Queue, observation
from opportunities import Observation, Publication, Window, classify, domain_for, publication

NOW = datetime(2025, 4, 7, 1, tzinfo=UTC)


def row(key="1", **fields):
    defaults = dict(source="linkedin-jobs", key=key, original=f"https://ma.linkedin.com/jobs/view/stage-{key}?trk=x",
                    canonical=f"https://www.linkedin.com/jobs/view/{key}", title="Stage data", provider="fixture",
                    queries=["stage"], location="Rabat")
    return Observation(**(defaults | fields))


def ingest(queue, *rows, now=NOW, days=7):
    win = Window(now, days)
    batch = Batch(rows[0].source, list(rows))
    run = queue.start_run(win, [batch.source])
    queue.store_batch(win, batch, run, {})
    queue.finish_run(run)
    return batch


class CalendarFitTests(unittest.TestCase):
    def test_transition_and_midnight(self):
        # Casablanca moved from UTC+0 to UTC+1 on April 6, 2025.
        win = Window(NOW, 2)
        self.assertEqual(win.start.isoformat(), "2025-04-06T00:00:00+00:00")
        self.assertEqual(win.indeed_hours, 26)
        self.assertEqual(win.linkedin_bucket, 604800)
        self.assertEqual(Window(NOW, 1).start.isoformat(), "2025-04-06T23:00:00+00:00")
        for raw, day in [("2025-04-06T23:00:00Z", "2025-04-07"), ("2025-04-06T22:59:59Z", "2025-04-06"),
                         ("2025-04-06", "2025-04-06"), ("2025-04-07T01:01:00Z", ""), ("2025-04-08", ""),
                         ("2025-04-07T00:00:00", ""), ("bad", ""), (None, "")]:
            self.assertEqual(publication(raw, "mark", NOW).day, day)

    def test_classification(self):
        for role, kind in [("stage de fin d’études", "pfe"), ("PFE", "pfe"), ("internship puis CDI", "internship"),
                           ("stagiaire", "internship"), ("Débutant", "entry"), ("Fresh graduate", "entry"),
                           ("entry-level", "entry"), ("backstage internal", "unknown")]:
            self.assertEqual(classify(row(title=role)).kind, kind)
        for title, content, expected in [("Data", "software", "ai"), ("Quality intern", "cloud", "dev"),
                                         ("GenAI et développement web", "", "both"), ("retail fair", "", "unknown"),
                                         ("IA ML", "", "ai"), ("Full-stack junior", "", "dev")]:
            self.assertEqual(domain_for(title, content), expected)
        post = row(source="linkedin-posts", location="", title="PFE")
        self.assertIn("uncertain", classify(post).reasons)
        self.assertTrue(classify(replace(post, content="Je recherche un stage")).exclude)
        self.assertFalse(classify(replace(post, content="Nous recrutons des stagiaires à Tanger")).exclude)
        self.assertTrue(classify(replace(post, location="France")).exclude)


class QueueTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "jobs.db"
        self.queue = Queue(self.path)
        self.addCleanup(self.queue.db.close)

    def test_upsert_merge_provenance_and_state(self):
        q = self.queue
        original = row(content="Rich description", level="description", published=publication("2025-04-06", "card", NOW))
        ingest(q, original)
        q.transition(1, "pending", "sending")
        later = NOW.replace(hour=5)
        ingest(q, row(queries=["other"]), now=later)
        job, sources = q.details(1)
        saved, first, last = sources[0]
        self.assertEqual((saved.content, saved.published.day, saved.queries),
                         ("Rich description", "2025-04-06", ["other", "stage"]))
        self.assertEqual((job["status"], first, last), ("sending", NOW.isoformat(), later.isoformat()))
        post = row("activity:123", source="linkedin-posts", original="https://www.linkedin.com/posts/slug",
                   apply_url=original.original)
        self.assertEqual(ingest(q, post).counts["updated/duplicate"], 1)
        self.assertEqual(len(q.details(1)[1]), 2)
        ingest(q, row("2", apply_url="https://example.org/careers"))
        ingest(q, row("3", apply_url="https://example.org/careers"))
        self.assertEqual(len(q.listing(Window(NOW, 7), "all", [], True)), 3)

    def test_specific_ats_shared_reference_and_multi_role(self):
        q = self.queue
        ats = "https://example.org/jobs/42"
        ingest(q, row("11", apply_url=ats + "?utm_source=a"), row("12"))
        post = row("activity:15", source="linkedin-posts", content="Plusieurs postes à Rabat", apply_url=ats)
        ingest(q, post)
        self.assertEqual(len(q.details(3)[1]), 1)
        ingest(q, replace(post, key="activity:16", content="Stage data à Rabat"))
        self.assertEqual(len(q.details(1)[1]), 2)
        ingest(q, row("12", apply_url=ats))
        self.assertEqual(q.related({ats}), {1, 2})
        self.assertEqual(q.details(2)[1][0][0].key, "12")

    def test_window_filters_and_date_upgrade(self):
        q = self.queue
        last = publication("2025-04-01", "card", NOW)
        old = publication("2025-03-31", "card", NOW)
        ingest(q, row("1"), row("2", published=last), row("3", published=old), row("4"))
        self.assertEqual(len(q.listing(Window(NOW, 7), "pending", [], False)), 3)
        out = ingest(q, row("1", published=old))
        self.assertEqual(out.counts["out-of-window"], 1)
        self.assertEqual(ingest(q, row("1")).counts["out-of-window"], 1)
        ingest(q, row("4", published=publication("2025-04-07", "card", NOW)))
        self.assertEqual(len(q.listing(Window(NOW, 1), "all", ["linkedin-jobs"], False)), 1)
        self.assertEqual(len(q.listing(Window(NOW, 1), "all", [], True)), 3)
        self.assertFalse(q.listing(Window(NOW, 7), "all", ["indeed"], True))
        self.assertEqual(observation(q.source("linkedin-jobs", "4")).published.day, "2025-04-07")

    def test_concurrent_collectors_and_senders(self):
        barrier = Barrier(2)
        def contender(_):
            with Queue(self.path) as q:
                barrier.wait()
                ingest(q, row())
                try:
                    q.transition(1, "pending", "sending")
                    return True
                except ValueError:
                    return False
        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sorted(pool.map(contender, range(2))), [False, True])
        self.assertEqual(len(self.queue.details(1)[1]), 1)

    def test_show_while_another_connection_holds_reserved_write_lock(self):
        ingest(self.queue, row("1"))
        with self.queue.transaction(), Queue(self.path) as reader:
            self.assertEqual(reader.details(1)[0]["status"], "pending")

    def test_partial_source_persisted(self):
        q = self.queue
        batches = [Batch("indeed", errors=["HTTP 429"]), Batch("linkedin-jobs", rows=[row()])]
        with patch("collectors.collect_source", side_effect=batches):
            outputs, code = collect_all(q, ["indeed", "linkedin-jobs"], [], 1, 2, NOW)
        self.assertEqual(code, 3)
        run = q.db.execute("SELECT * FROM collection_runs").fetchone()
        self.assertTrue(run["finished"])
        self.assertEqual(json.loads(run["outcomes"]), outputs)
        self.assertEqual(q.details(1)[1][0][0].source, "linkedin-jobs")

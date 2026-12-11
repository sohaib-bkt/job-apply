import asyncio
import json
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from bs4 import BeautifulSoup
from mcp.types import CallToolResult, TextContent

import collectors
import post_collector as posts
from collector_common import Batch, SourceError, linkedin_page
from job_queue import Queue
from opportunities import CASABLANCA, Window, classify, post_key

FIX = Path(__file__).parent / "fixtures"
NOW = datetime(2026, 12, 11, 10, tzinfo=UTC)
WIN = Window(NOW, 7)


def soup(name):
    return BeautifulSoup((FIX / name).read_text(), "html.parser")


def raw_job(key="ab", raw_date=1796858123000):
    return {"key": key, "title": "Stage data", "sourceEmployerName": "Example", "employer": None,
            "dateOnIndeed": raw_date, "location": {"city": "Rabat", "countryCode": "MA"},
            "attributes": [], "compensation": {"baseSalary": None, "currencyCode": None, "estimated": None}, "description": {"html": "<p>Stage de fin d’études</p>"},
            "recruit": {"viewJobUrl": "https://example.org/jobs/42"}}


def page(jobs, cursor=None):
    return SimpleNamespace(status_code=200, json=lambda: {"data": {"jobSearch": {
        "pageInfo": {"nextCursor": cursor}, "results": [{"job": job} for job in jobs]}}})


class BoardTests(unittest.TestCase):
    def indeed(self, pages, limit=5, queries=("stage",)):
        with patch("jobspy.indeed.create_session") as create:
            session = create.return_value
            session.post.side_effect = pages
            batch = collectors.collect_source("indeed", queries, WIN, limit, None)
            config = create.call_args.args[1]
            self.assertEqual(config.country_indeed.value, "morocco")
            self.assertEqual(config.location, "Morocco")
            self.assertEqual(config.hours_old, WIN.indeed_hours)
            self.assertEqual(config.results_wanted, limit)
            self.assertEqual(config.description_format.value, "plain")
            self.assertEqual([s.value for s in config.site_name], ["indeed"])
            return batch, session.post.call_count

    def test_indeed_raw_and_unknown(self):
        jobs = [raw_job(), raw_job("cd", "bad"), raw_job("ef")]
        del jobs[2]["dateOnIndeed"]
        batch, _ = self.indeed([page(jobs)])
        a, b, c = batch.rows
        self.assertEqual(a.key, "ab")
        self.assertIn("Rabat", a.location)
        self.assertIn("Morocco", a.location)
        self.assertEqual(a.published.raw, str(jobs[0]["dateOnIndeed"]))
        self.assertEqual(a.published.precision, "instant")
        self.assertEqual((b.published.precision, c.published.precision), ("unknown", "unknown"))
        self.assertIn("Stage", a.content)
        self.assertEqual(a.apply_url, "https://example.org/jobs/42")

    def test_indeed_empty_block_partial_malformed_cap(self):
        blocked = SimpleNamespace(status_code=429)
        self.assertEqual(self.indeed([page([])])[0].summary()["status"], "empty")
        batch, calls = self.indeed([blocked], queries=("first", "second"))
        self.assertEqual((batch.summary()["status"], calls), ("failed", 1))
        batch, _ = self.indeed([page([raw_job()], "next"), blocked])
        self.assertEqual((len(batch.rows), batch.summary()["status"]), (1, "partial"))
        batch, calls = self.indeed([page([raw_job()], "next"), page([raw_job("cd")], "more")])
        self.assertEqual((calls, batch.summary()["truncated"], batch.summary()["status"]), (2, 1, "ok"))
        batch, _ = self.indeed([page([raw_job(), dict(raw_job("oops"), title=None)])])
        self.assertEqual(batch.summary()["status"], "partial")

    def test_guest_cards_repeat_and_enrich(self):
        with patch("collectors.linkedin_page", return_value=(soup("cards.html"), "url")) as get:
            batch = collectors.collect_source("linkedin-jobs", ["q"], WIN, 5, None)
        self.assertEqual(get.call_count, 2)
        self.assertEqual(get.call_args.args[1]["start"], 2)
        first, second = batch.rows
        self.assertEqual((first.key, first.published.day, first.published.precision), ("101", "2026-12-10", "day"))
        self.assertEqual(second.published.precision, "unknown")
        self.assertTrue(classify(second).exclude)
        detail = BeautifulSoup('<div class="show-more-less-html__markup">Longer description</div>', "html.parser")
        with patch("collectors.linkedin_page", return_value=(detail, collectors.GUEST + "/jobPosting/101")) as get:
            self.assertEqual(collectors.enrich_job(first).content, "Longer description")
            self.assertTrue(get.call_args.args[0].endswith("/jobPosting/101"))

        with patch("collectors.linkedin_page", return_value=(detail, "https://www.linkedin.com/jobs/view/999")):
            with self.assertRaisesRegex(SourceError, "identity mismatch"):
                collectors.enrich_job(first)

    def test_guest_empty_block_and_unrecognized(self):
        for html in ("", "<div class='no-results'></div>"):
            self.assertEqual(collectors.parse_cards(BeautifulSoup(html, "html.parser"), "q", NOW), ([], 0))
        with self.assertRaises(SourceError):
            collectors.parse_cards(BeautifulSoup("<p>brand new template</p>", "html.parser"), "q", NOW)
        for code, html, stop in ((429, "", True), (200, "<title>LinkedIn Login</title>", True),
                                 (503, "", False), (403, "", True)):
            with patch("collector_common.requests.get") as get:
                response = get.return_value.__enter__.return_value
                response.is_redirect = False
                response.status_code = code
                response.iter_content.return_value = [html.encode()]
                with self.assertRaises(SourceError) as err:
                    linkedin_page("https://www.linkedin.com/posts/x")
                self.assertEqual(err.exception.stop, stop)

    def test_public_post_with_optional_sign_in(self):
        with patch("collector_common.requests.get") as get:
            response = get.return_value.__enter__.return_value
            response.is_redirect = False
            response.status_code = 200
            response.url = hit()["url"]
            html = '<form action="/uas/login-submit"></form>' + (FIX / "post.html").read_text()
            response.iter_content.return_value = [html.encode()]
            page, _ = linkedin_page(response.url)
            self.assertTrue(posts.primary_post(page, "activity:123"))


def result(rows):
    return CallToolResult(content=[TextContent(type="text", text=json.dumps({"results": rows}))])


def hit(key=123):
    return {"url": f"https://ma.linkedin.com/posts/example_activity-{key}-abc?trk=index",
            "title": "Stage data", "author": "Indexed author", "text": "Nous recrutons à Rabat",
            "publishedDate": "2026-12-10T00:00:00Z"}


class PostTests(unittest.TestCase):
    def test_search_contract_and_aliases(self):
        session = AsyncMock()
        session.call_tool.return_value = result([hit(), {"url": "https://linkedin.com.evil.invalid/posts/x"}])
        batch, found = Batch("linkedin-posts"), {}
        asyncio.run(posts.discover(session, batch, ["stage", "dev"], WIN, 3, found))
        self.assertEqual(len(found), 1)
        self.assertEqual(found["activity:123"].queries, ["dev", "stage"])
        self.assertEqual(batch.counts["out-of-scope"], 4)
        self.assertEqual(session.call_tool.call_count, 4)
        name, params = session.call_tool.call_args_list[0].args
        self.assertEqual(name, "web_search_advanced_exa")
        self.assertEqual(params["startPublishedDate"], WIN.start.isoformat())
        self.assertIn("Morocco", params["query"])
        self.assertNotIn("startPublishedDate", session.call_tool.call_args_list[1].args[1])
        for url in ("https://linkedin.com/in/test", "http://linkedin.com/posts/x", "https://linkedin.com@other.org/posts/hi"):
            self.assertIsNone(post_key(url))
        self.assertEqual(post_key("https://www.linkedin.com/feed/update/urn:li:activity:123/")[0], "activity:123")

    def test_primary_metadata_and_identity(self):
        row = posts.indexed_row(hit(), "stage")
        with patch("post_collector.linkedin_page", return_value=(soup("post.html"), row.original)):
            full = posts.enrich_post(row, NOW)
        self.assertEqual((full.published.raw, full.published.day), ("2026-12-09T23:15:23Z", WIN.now.replace(day=9, hour=23, minute=15).astimezone(
            CASABLANCA).date().isoformat()))
        self.assertEqual((full.author, full.apply_url), ("Example Co", "https://example.org/jobs/42"))
        self.assertEqual(full.level, "description")
        with patch("post_collector.linkedin_page", return_value=(soup("post.html"), hit(222)["url"])):
            with self.assertRaises(SourceError):
                posts.enrich_post(row, NOW)

    def test_invalid_envelopes_and_rate_limit(self):
        for payload in ("no JSON", "{}", '{"results":{}}'):
            with self.assertRaises(SourceError):
                posts.exa_results(CallToolResult(content=[TextContent(type="text", text=payload)]))
        session = AsyncMock()
        session.call_tool.return_value = CallToolResult(isError=True, content=[TextContent(type="text", text="HTTP 429")])
        batch = Batch("linkedin-posts")
        asyncio.run(posts.discover(session, batch, ["one", "two"], WIN, 3, {}))
        self.assertEqual((session.call_tool.call_count, batch.summary()["status"]), (1, "failed"))

    def test_malformed_results_are_failed_searches(self):
        session = AsyncMock()
        session.call_tool.return_value = result([{"unexpectedField": 42}])
        batch = Batch("linkedin-posts")
        asyncio.run(posts.discover(session, batch, ["one"], WIN, 3, {}))
        self.assertEqual(batch.summary()["status"], "failed")

    def test_blocked_and_capped_snippets(self):
        async def search(batch, queries, win, limit, candidates):
            for k in range(9):
                row = posts.indexed_row(hit(k), "stage")
                candidates[row.key] = row
        for issue, calls in ((SourceError("HTTP 403", True), 1), (SourceError("HTTP 404"), 6)):
            with tempfile.TemporaryDirectory() as temp, Queue(Path(temp) / "q") as queue:
                batch = Batch("linkedin-posts")
                with patch("post_collector.search", search), patch("post_collector.enrich_post", side_effect=issue) as fetch:
                    posts.collect_posts(batch, [], WIN, 10, queue)
                self.assertEqual(fetch.call_count, calls)
                self.assertEqual(batch.summary()["status"], "partial")
                self.assertEqual(len(batch.rows), 9)
                self.assertTrue(all(r.index_hint and not r.published.day and r.level == "snippet" for r in batch.rows))

"""Bounded board adapters and collection orchestration."""
import logging
import re
from dataclasses import replace
from datetime import UTC, datetime
from urllib.parse import urlsplit

from jobspy.indeed import Indeed
from jobspy.model import Country, DescriptionFormat, ScraperInput, Site

from collector_common import MAX_CONTENT, Batch, SourceError, bounded_bytes, linkedin_page, node_text, provider_error
from opportunities import Observation, Window, board_key, publication
from post_collector import collect_posts
from scraper import extract_email

BOARD_QUERIES = ("stage PFE", "stage informatique", "stage data", "software internship",
                 "développeur junior", "data junior", "entry level software")
GUEST = "https://www.linkedin.com/jobs-guest/jobs/api"


class MoroccoIndeed(Indeed):
    """Hooks are specific to JobSpy 1.5.0, whose scrape() catches per-page exceptions."""
    def __init__(self):
        super().__init__()
        self.log = logging.getLogger("job_apply.indeed.quiet")
        if not self.log.handlers:
            self.log.addHandler(logging.NullHandler())
        self.log.propagate = False
        self.raw_dates = {}
        self.pages = 0
        self.invalid = 0
        self.capped = False

    @staticmethod
    def _bound_response(response, **kwargs):
        # requests invokes response hooks before its eager body read. JobSpy calls
        # response.json() afterwards, so keep the checked bytes on that same response.
        try:
            response._content = bounded_bytes(response, 2_000_000) if response.status_code == 200 else b""
        finally:
            response.close()
        return response

    def _build_query(self, filters, cursor):
        if self.pages >= 2:
            self.capped = True
            raise ValueError("page cap")
        if self.pages == 0:
            self.session.hooks["response"].append(self._bound_response)
        self.pages += 1
        query = super()._build_query(filters, cursor)
        return query.replace("limit: 100", f"limit: {self.scraper_input.results_wanted}")

    def _process_job(self, raw):
        raw_date = raw.get("dateOnIndeed")
        # The dependency requires an integer even on otherwise usable undated jobs.
        normalized = raw
        if type(raw_date) is not int or not 0 < raw_date < 253402300799000:
            normalized = dict(raw, dateOnIndeed=0)
        try:
            if not raw.get("key") or not raw.get("title"):
                raise ValueError("missing job identity")
            job = super()._process_job(normalized)
        except Exception:
            self.invalid += 1
            raise
        self.raw_dates[job.id] = raw_date
        return job


def indeed_query(batch, query, win, limit):
    client = MoroccoIndeed()
    try:
        jobs = client.scrape(ScraperInput(
            site_name=[Site.INDEED], search_term=query, location="Morocco", country_indeed=Country.MOROCCO,
            hours_old=win.indeed_hours, results_wanted=limit, description_format=DescriptionFormat.PLAIN,
        ))
    finally:
        if getattr(client, "session", None):
            client.session.close()
    for job in jobs[:limit]:
        identity = board_key(job.job_url)
        if not identity:
            batch.problem(SourceError("unrecognized Indeed job URL"))
            continue
        raw = client.raw_dates.get(job.id)
        pub = publication(raw, "dateOnIndeed", win.now) if raw is not None else publication(
            job.date_posted, "JobSpy date_posted", win.now)
        content = (job.description or "")[:MAX_CONTENT]
        batch.rows.append(Observation(
            "indeed", identity[1], job.job_url, f"https://ma.indeed.com/viewjob?jk={identity[1]}",
            job.title, "JobSpy Indeed", company=job.company or "",
            location=job.location.display_location() if job.location else "",
            field_type=" ".join(t.value for t in (job.job_type or [])),
            content=content, level="description" if content else "card",
            contact=extract_email(content) or "", apply_url=job.job_url_direct or "",
            queries=[query], published=pub))
    batch.counts["found"] += len(jobs) + client.invalid
    batch.counts["truncated"] += int(client.capped or len(jobs) >= limit)
    if client.invalid:
        issue = SourceError("malformed Indeed job records")
        batch.problem(issue)
        if not jobs and not client.error:
            raise issue
    if client.error and not client.capped:
        raise provider_error(client.error)


def parse_cards(soup, query, now):
    cards = soup.select(".base-card, [data-entity-urn^='urn:li:jobPosting:']")
    if not cards:
        if not str(soup).strip() or soup.select_one(".no-results, .jobs-search-no-results") or re.search(
                r"\bno (?:matching )?(?:jobs|results) found\b", soup.get_text(" ", strip=True), re.I):
            return [], 0
        raise SourceError("unrecognized LinkedIn jobs page")
    result = []
    malformed = 0
    for card in cards:
        a = card.select_one("a.base-card__full-link, a[href*='/jobs/view/']")
        url = a.get("href", "") if a else ""
        identity = board_key(url)
        urn = re.fullmatch(r"urn:li:jobPosting:(\d+)", card.get("data-entity-urn", ""))
        key = urn[1] if urn else identity[1] if identity else ""
        title = node_text(card, ".base-search-card__title")
        if not key or not title or (identity and identity != ("linkedin-jobs", key)):
            malformed += 1
            continue
        canonical = "https://www.linkedin.com/jobs/view/" + key
        day = card.select_one("time[datetime]")
        result.append(Observation(
            "linkedin-jobs", key, url if identity else canonical, canonical, title, "LinkedIn guest jobs",
            company=node_text(card, ".base-search-card__subtitle"),
            location=node_text(card, ".job-search-card__location"), queries=[query],
            published=publication(day.get("datetime") if day else None, "card time[datetime]", now)))
    return result, malformed


def linkedin_query(batch, query, win, limit):
    seen = set()
    start = 0
    for _ in range(2):
        soup, _url = linkedin_page(GUEST + "/seeMoreJobPostings/search", {
            "keywords": query, "location": "Morocco", "start": start, "f_TPR": f"r{win.linkedin_bucket}"})
        rows, invalid = parse_cards(soup, query, win.now)
        if invalid:
            issue = SourceError("malformed LinkedIn cards")
            batch.problem(issue)
            if not rows:
                raise issue
        fresh = [row for row in rows if row.key not in seen]
        if not fresh:
            return
        remaining = limit - len(seen)
        batch.rows.extend(fresh[:remaining])
        batch.counts["found"] += len(fresh[:remaining]) + invalid
        seen.update(r.key for r in fresh)
        if len(seen) >= limit:
            batch.counts["truncated"] += 1
            return
        start += len(rows) + invalid
    batch.counts["truncated"] += 1


def enrich_job(row):
    if not row.key.isdigit():
        raise SourceError("missing numeric posting ID")
    url = GUEST + "/jobPosting/" + row.key
    soup, final = linkedin_page(url)
    if urlsplit(final).path.rstrip("/") != urlsplit(url).path and board_key(final) != ("linkedin-jobs", row.key):
        raise SourceError("job detail redirect identity mismatch")
    element = soup.select_one(".show-more-less-html__markup")
    if not element or not (text := element.get_text("\n", strip=True)):
        raise SourceError("job detail description unavailable")
    return replace(row, content=text[:MAX_CONTENT], level="description",
                   contact=extract_email(text) or row.contact, diagnostic="")


def collect_source(source, queries, win, limit, queue):
    batch = Batch(source)
    if source == "linkedin-posts":
        collect_posts(batch, queries, win, limit, queue)
    else:
        fetch = indeed_query if source == "indeed" else linkedin_query
        for query in queries or BOARD_QUERIES:
            try:
                fetch(batch, query, win, limit)
                batch.complete_queries += 1
            except Exception as err:
                issue = provider_error(err)
                batch.problem(issue)
                if issue.stop:
                    break
    return batch


def collect_all(queue, sources, queries, days, limit, now=None, report=None):
    win = Window(now or datetime.now(UTC), days)
    run_id = queue.start_run(win, sources)
    outcomes = {}
    for source in sources:
        batch = collect_source(source, queries, win, limit, queue)
        queue.store_batch(win, batch, run_id, outcomes)
        if report:
            report(source, outcomes[source])
    queue.finish_run(run_id)
    statuses = {item["status"] for item in outcomes.values()}
    code = 1 if statuses == {"failed"} else 3 if statuses & {"partial", "failed"} else 0
    return outcomes, code

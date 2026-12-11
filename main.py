import json
import re
import subprocess
import sqlite3
import sys
from datetime import UTC, datetime
from pathlib import Path

import typer
from rich.console import Console
from rich.panel import Panel
from rich.text import Text
from requests import RequestException

from collector_common import SourceError

from config import GITHUB_USERNAME, LOG_PATH, ROOT, gmail_credentials, queue_path
from emailer import BeforeDelivery, build_message, deliver, recipient
from github import fetch_repos
from job_queue import Queue, richness
from llm import generate
from opportunities import SOURCES, Window, classify, domain_for
from resume import load_resume
from scraper import extract_email, fetch_job_text

CV_DIR = ROOT / "cv"
CV_MAP = {"ai": "CV2.pdf", "dev": "CV3.pdf"}
app = typer.Typer(invoke_without_command=True, no_args_is_help=False, add_completion=False,
                  help="Collect Moroccan opportunities and prepare French applications.", pretty_exceptions_enable=False)
jobs = typer.Typer(no_args_is_help=True, help="Review the local opportunity queue.")
app.add_typer(jobs, name="jobs")
console = Console(markup=False, highlight=False)


def literal(value, style=None):
    # Preserve Rich markup as text and prevent provider-controlled terminal escapes.
    return Text(re.sub(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]", "", str(value)), style=style)


def pasted_url(url):
    try:
        return fetch_job_text(url)
    except SourceError as err:
        fail(err)
    except RequestException:
        fail("Could not fetch the posting. Paste the description instead.")


def fail(message):
    console.print(literal(message, style="red"))
    raise typer.Exit(1)


def _read_paste():
    console.print("Paste the job description and finish with Ctrl-D on an empty line.")
    if not sys.stdin.isatty():
        return sys.stdin.read().strip()
    lines = []
    try:
        while True:
            lines.append(input())
    except EOFError:
        return "\n".join(lines).strip()


def selected_sources(values):
    for source in values or []:
        if source not in SOURCES:
            raise typer.BadParameter(f"Unknown source {source}. Choose from {', '.join(SOURCES)}.", param_hint="--source")
    return list(dict.fromkeys(values or []))


def review(job_text, title, email, preview_only, yes, subject, resume, queue=None, job_id=None, url=""):
    if not job_text.strip():
        fail("No job description supplied.")
    if job_id is None or not preview_only:
        email = typer.prompt("Recruiter email", default=email or None).strip()
        try:
            recipient(email)
        except ValueError as err:
            fail(err)
    try:
        path = Path(resume) if resume is not None else CV_DIR / CV_MAP.get(domain_for(title, job_text), "CV1.pdf")
        selected = load_resume(path)
    except ValueError as err:
        fail(err)
    console.print(f"Selected CV: {selected.path}")
    try:
        repos = fetch_repos(GITHUB_USERNAME)
    except (OSError, RuntimeError, subprocess.TimeoutExpired) as err:
        fail(f"Could not read GitHub repositories ({type(err).__name__}). Check gh access.")
    console.print("Generating French cover letter…")
    try:
        data = generate(job_text, selected.text, repos, subject_override=subject)
    except RuntimeError as err:
        fail(err)
    subj = subject if subject is not None else data["subject"]
    body = data["cover_letter"]
    console.print(Panel(literal(f"To: {email or '(unspecified)'}\nSubject: {subj}\n\n{body}\n\nAttachment: {selected.path}"),
                        title="Preview", style="green"))
    if preview_only:
        console.print("Preview complete.")
        return
    if not yes and not typer.confirm("Send this email?"):
        console.print("Cancelled.")
        return
    try:
        credentials = gmail_credentials()
        msg = build_message(email, subj, body, selected.path, selected.data, credentials[0])
        if queue:
            queue.transition(job_id, "pending", "sending")
    except (ValueError, OSError, sqlite3.Error) as err:
        fail(err)
    try:
        deliver(msg, credentials)
    except BeforeDelivery as err:
        if queue:
            try:
                queue.transition(job_id, "sending", "pending")
            except (sqlite3.Error, ValueError):
                fail(f"Delivery failed before acceptance and the claim could not be released. Reconcile ID {job_id}.")
        fail(err)
    except Exception:
        fail("SMTP delivery is uncertain. Check Gmail Sent before retrying." +
             (f" Reconcile ID {job_id} with jobs resolve-send." if queue else ""))
    if queue:
        try:
            queue.transition(job_id, "sending", "sent")
        except (ValueError, sqlite3.Error):
            fail(f"Gmail accepted the message; queue update failed. Check Sent and reconcile ID {job_id}.")
    console.print("Sent.")
    entry = {"timestamp": datetime.now(UTC).isoformat(), "to": email, "subject": subj,
             "matched_repos": data.get("matched_repos", []), "notes": data.get("notes", ""), "status": "sent"}
    if queue:
        entry.update(opportunity_id=job_id, source_url=url)
    try:
        LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        with LOG_PATH.open("a", encoding="utf-8") as out:
            out.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except OSError:
        fail("Gmail accepted the message. Writing the application log failed.")
    console.print(f"Logged to {LOG_PATH}")


@app.callback()
def run(ctx: typer.Context,
        dry_run: bool = typer.Option(False, "--dry-run", help="Preview a pasted application."),
        yes: bool = typer.Option(False, "--yes", "-y", help="Skip the pasted application's final confirmation."),
        subject: str | None = typer.Option(None, "--subject"),
        resume: Path | None = typer.Option(None, "--resume")):
    if ctx.invoked_subcommand:
        if dry_run or yes or subject is not None or resume is not None:
            raise typer.BadParameter("Root options apply to pasted applications. Put stored-job options after apply ID.")
        return
    mode = typer.prompt("Input mode (text/url)", default="text")
    if mode.strip().lower().startswith("u"):
        text = pasted_url(typer.prompt("Job posting URL"))
    else:
        text = _read_paste()
        if text.startswith(("https://", "http://")) and len(text.split()) == 1:
            text = pasted_url(text)
    review(text, (text.splitlines() or [""])[0], extract_email(text), dry_run, yes, subject, resume)


@app.command()
def collect(days: int = typer.Option(7, min=1, max=30),
            source: list[str] | None = typer.Option(None, "--source", help="indeed, linkedin-jobs or linkedin-posts. Repeatable."),
            query: list[str] | None = typer.Option(None, "--query", help="Override preset searches. Repeat up to four times."),
            limit_per_query: int = typer.Option(10, min=1, max=20)):
    """Search public sources and save candidates to the local queue."""
    from collectors import collect_all
    sources = selected_sources(source) or list(SOURCES)
    if query and (len(query) > 4 or any(not q.strip() for q in query)):
        raise typer.BadParameter("Supply up to four nonempty queries.", param_hint="--query")

    def report(source, result):
        counts = "  ".join(f"{k}={v}" for k, v in result.items() if k not in ("status", "messages"))
        console.print(f"{source}  {result['status']}  {counts}")
        for message in result["messages"]:
            console.print(f"  {message}")

    with Queue(queue_path()) as queue:
        _, code = collect_all(queue, sources, query, days, limit_per_query, report=report)
    raise typer.Exit(code)


@jobs.command("list")
def list_jobs(days: int = typer.Option(7, min=1, max=30),
              all_dates: bool = typer.Option(False, "--all", help="Include all publication dates."),
              source: list[str] | None = typer.Option(None, "--source"),
              status: str = typer.Option("pending", help="pending, sending, sent or all.")):
    """List recent opportunities, followed by candidates with unknown dates."""
    if status not in ("pending", "sending", "sent", "all"):
        raise typer.BadParameter("Choose pending, sending, sent or all.", param_hint="--status")
    sources = selected_sources(source)
    with Queue(queue_path()) as queue:
        entries = queue.listing(Window(datetime.now(UTC), days), status, sources, all_dates)
    if not entries:
        console.print("No matching opportunities.")
    first_unknown = True
    for job, row, day, names in entries:
        if not day and first_unknown:
            console.print(Text("Publication date unknown", style="bold"))
            first_unknown = False
        fit = classify(row)
        console.print(literal(f"#{job['id']}  {row.title}  |  {row.company or row.author or 'unknown employer'}"))
        console.print(literal(f"  {row.location or 'location uncertain'}  |  {day or 'unknown'} "
                      f"({row.published.precision if day else 'unknown'})  |  {fit.kind}  |  "
                      f"{fit.domain}, fit {fit.score}/9  |  {job['status']}  |  {', '.join(names)}"))


@jobs.command()
def show(job_id: int):
    """Inspect saved source evidence offline."""
    with Queue(queue_path()) as queue:
        try:
            job, records = queue.details(job_id)
        except ValueError as err:
            fail(err)
        console.print(f"Opportunity #{job_id}  {job['status']}  |  first seen {job['first_seen']}  |  last seen {job['last_seen']}")
        if job["intent_at"] or job["sent_at"]:
            console.print(f"Send intent {job['intent_at']}  |  sent {job['sent_at'] or 'unconfirmed'}")
        for row, first, last in records:
            fit, pub = classify(row), row.published
            lines = [f"{row.title}  |  {row.source} ({row.provider})", f"Original: {row.original}",
                     f"Canonical: {row.canonical}", f"Company/author: {row.company or row.author or 'unknown'}",
                     f"Location: {row.location or 'uncertain'}", f"Fit {fit.score}/9: {fit.reasons}",
                     f"Publication: {pub.day or 'unknown'} ({pub.precision})  UTC: {pub.utc or '—'}",
                     f"Date evidence: {pub.evidence or 'none'}  raw: {pub.raw or '—'}",
                     f"Index date hint: {row.index_hint or '—'}", f"First seen: {first}  Last seen: {last}",
                     f"Queries: {', '.join(row.queries)}", f"Application link: {row.apply_url or 'none recorded'}",
                     f"Application email: {row.contact or 'none recorded'}"]
            shared = queue.related(row.references()) - {job_id}
            if shared:
                lines.append(f"Shared reference with separate queue IDs: {sorted(shared)}")
            if row.diagnostic:
                lines.append(f"Enrichment: {row.diagnostic}")
            lines.append(f"{row.level.capitalize()}: {row.content or '(title only)'}")
            console.print(Panel(literal("\n".join(lines))))


def stored_content(queue, row):
    if row.level == "card" and row.source == "linkedin-jobs":
        from collectors import enrich_job, provider_error
        try:
            enriched = enrich_job(row)
        except Exception as err:
            console.print(f"LinkedIn detail unavailable: {provider_error(err)}")
        else:
            queue.enrich(enriched)
            row = enriched
    description = row.content
    if row.level != "description":
        console.print(literal(f"Only a {row.level} is available.\n{row.title}\n{description}"))
        if typer.confirm("Paste a complete description?", default=False):
            description = _read_paste()
            if not description:
                fail("No description pasted.")
        elif not typer.confirm("Use the visible excerpt?", default=True):
            raise typer.Exit()
    return "\n".join(filter(None, [row.title, row.company or row.author, row.location, description]))


@app.command()
def apply(job_id: int, resume: Path | None = typer.Option(None, "--resume"),
          subject: str | None = typer.Option(None, "--subject"),
          send: bool = typer.Option(False, "--send", help="Prompt for recipient and confirmation after preview.")):
    """Draft an application for a saved opportunity. Defaults to preview."""
    with Queue(queue_path()) as queue:
        try:
            job, records = queue.details(job_id)
        except ValueError as err:
            fail(err)
        if send and job["status"] != "pending":
            fail(f"Opportunity {job_id} is {job['status']}.")
        rows = [r for r, _, _ in records]
        row = max(rows, key=richness)
        text = stored_content(queue, row)
        email = extract_email(text) or next((r.contact for r in rows if r.contact), "")
        review(text, row.title, email, not send, False, subject, resume, queue, job_id, row.original)


@jobs.command("resolve-send")
def resolve_send(job_id: int, as_status: str = typer.Option(..., "--as")):
    """After the send process stops, check Gmail Sent and reconcile a sending ID."""
    if as_status not in ("pending", "sent"):
        raise typer.BadParameter("Choose pending or sent.", param_hint="--as")
    with Queue(queue_path()) as queue:
        try:
            queue.transition(job_id, "sending", as_status)
        except ValueError as err:
            fail(err)
    console.print(f"Opportunity {job_id} marked {as_status}.")


if __name__ == "__main__":
    app()

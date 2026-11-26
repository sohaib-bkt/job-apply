import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import typer
from rich.console import Console
from rich.panel import Panel

from config import RESUME_PATH, GITHUB_USERNAME, LOG_PATH
from resume import extract_resume_text
from scraper import fetch_job_text, extract_email
from github import fetch_repos
from llm import generate
from emailer import send_email

app = typer.Typer(add_completion=False)
console = Console()


def _read_paste():
    console.print("Paste the job description (end with Ctrl-D on an empty line):")
    if not sys.stdin.isatty():
        return sys.stdin.read().strip()
    lines = []
    try:
        while True:
            line = input()
            lines.append(line)
    except EOFError:
        pass
    return "\n".join(lines).strip()


@app.command()
def run(
    dry_run: bool = typer.Option(False, "--dry-run", help="Generate but do not send."),
    yes: bool = typer.Option(False, "--yes", "-y", help="Skip confirmation prompt."),
    subject: str = typer.Option(None, "--subject", help="Override subject."),
    resume: str = typer.Option(None, "--resume", help="Resume path override."),
):
    console.print(Panel("Job Apply CLI", style="bold cyan"))

    mode = typer.prompt("Input mode (text/url)", default="text")
    job_text = ""
    if mode.strip().lower().startswith("u"):
        url = typer.prompt("Job posting URL")
        console.print("Fetching...")
        job_text = fetch_job_text(url)
        console.print(f"Fetched {len(job_text)} chars.")
    else:
        job_text = _read_paste()

    # Auto-detect URL pasted as text
    stripped = job_text.strip()
    if stripped.startswith("http://") or stripped.startswith("https://"):
        console.print("Detected URL, fetching...")
        job_text = fetch_job_text(stripped)

    if not job_text:
        console.print("No job text. Aborting.")
        raise typer.Exit(1)

    email = extract_email(job_text)
    if email:
        email = typer.prompt("Recruiter email", default=email)
    else:
        email = typer.prompt("Recruiter email")
    console.print(f"Recipient: {email}")

    resume_path = resume or str(RESUME_PATH)
    console.print("Loading resume...")
    resume_text = extract_resume_text(resume_path)
    console.print("Fetching GitHub repos...")
    repos = fetch_repos(GITHUB_USERNAME)
    console.print(f"Found {len(repos)} repos.")

    console.print("Generating cover letter (LLM)...")
    data = generate(job_text, resume_text, repos, subject_override=subject)
    subj = data["subject"]
    body = data["cover_letter"]
    matched = data.get("matched_repos", [])

    console.print(Panel(
        f"To: {email}\nSubject: {subj}\n\n{body}\n\nAttachment: {resume_path}",
        title="Preview",
        style="green",
    ))

    if dry_run:
        console.print("[yellow]Dry run: not sending.[/yellow]")
        return
    if not yes:
        if not typer.confirm("Send this email?"):
            console.print("Cancelled.")
            raise typer.Exit(0)

    send_email(email, subj, body, resume_path)
    console.print("[green]Sent.[/green]")

    entry = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "to": email,
        "subject": subj,
        "matched_repos": matched,
        "notes": data.get("notes", ""),
        "status": "sent",
    }
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(LOG_PATH, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    console.print(f"Logged to {LOG_PATH}")


if __name__ == "__main__":
    app()

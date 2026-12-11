# Job Apply CLI

Collect Moroccan PFE, internship and junior opportunities, then prepare French application emails using your CV and GitHub projects.

The Python CLI searches three sources, saves results in SQLite, and lets you review each opportunity before generating a letter. Saved applications default to preview; email delivery requires explicit action and confirmation.

## Features

- Indeed Morocco, LinkedIn Jobs and public LinkedIn recruitment posts.
- Today/recent filters using calendar dates in `Africa/Casablanca`.
- PFE, internship and entry-level classification with fit evidence and uncertain matches kept visible.
- Persistent opportunity IDs, duplicate detection and source provenance.
- French letters through an OpenAI-compatible LLM endpoint, informed by relevant GitHub projects.
- CV selection before generation: AI/data, software development, or combined.
- The same PDF snapshot supplies the letter's CV text and the email attachment.
- Gmail delivery, application logs and recovery for uncertain send outcomes.

## Workflow

```text
Collect → Deduplicate → Review queue → Select CV → Generate letter → Preview → Confirm email
```

Website application forms and account sign-in are currently manual. Browser-assisted submissions performed by an assistant are separate from this project's CLI features. Collection runs on demand; the project does not install a daily scheduler.

## Requirements and installation

Use Python 3.12. Collection requires internet access but no Gmail or LLM credentials. Letter generation also needs the [GitHub CLI](https://cli.github.com/) and an OpenAI-compatible chat endpoint. Email delivery requires Gmail credentials.

```sh
git clone https://github.com/sohaib-bkt/job-apply.git
cd job-apply
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
cp .env.example .env
```

Use a Python 3.12 interpreter when creating the environment. If you already have a `.env`, preserve it and add missing settings instead of replacing it. PDF extraction prefers `pdftotext`, with `pypdf` as a fallback.

## Configuration

Edit `.env` using the supplied placeholders:

| Variable | Purpose |
| --- | --- |
| `JOB_APPLY_DB` | Optional SQLite path; defaults to `job-apply.sqlite3` beside `main.py`. |
| `EXA_API_KEY` | Optional key for public post discovery through Exa MCP. Omit for keyless access, subject to rate limits. |
| `GITHUB_USERNAME` | Account whose public GitHub repositories inform the letter. |
| `LLM_BASE_URL` | OpenAI-compatible API base URL, including `/v1` where required. |
| `LLM_MODEL` | Model exposed by the configured endpoint. |
| `LLM_API_KEY` | Endpoint key, if required. |
| `GMAIL_ADDRESS` | Sender's Gmail address. |
| `GMAIL_APP_PASSWORD` | Gmail app password, checked when sending. |
| `LOG_PATH` | Optional successful-application JSONL log path. |

The default LLM configuration targets Groq. Another compatible hosted or local endpoint can be configured. For GitHub project retrieval, authenticate with `gh auth login`.

### Candidate and CV setup

This started as a personal tool. For another candidate, set the account settings above, replace the candidate name and fallback GitHub URL in `llm.py`, and update the sender display name in `emailer.py`.

Supply your own PDFs using this mapping:

| File | Role |
| --- | --- |
| `cv/CV2.pdf` | AI and data |
| `cv/CV3.pdf` | Software development |
| `cv/CV1.pdf` | Mixed or unclear roles |

Alternatively, pass `--resume /path/to/cv.pdf` for an individual application. The override takes precedence: generation and email attachment use the same selected PDF bytes.

## Collect opportunities

```sh
# All three sources, covering the last seven calendar dates
python main.py collect

# Today in Casablanca time
python main.py collect --days 1

# Choose sources and a custom search
python main.py collect --days 7 --source indeed --source linkedin-jobs \
  --query "stage PFE data" --limit-per-query 5

# Search recruitment posts
python main.py collect --source linkedin-posts --query "recrutement PFE informatique"
```

`--days` accepts 1–30. `--limit-per-query` accepts 1–20 and defaults to 10. Repeat `--source` to select sources. Up to four `--query` values replace the presets. Default searches cover PFE, internships and junior software/data roles in French and English.

Publication dates, discovery dates and index hints remain distinct. Unknown publication dates are labeled unknown: discovering a post today does not mean it was published today.

### Source coverage

| Source | Collection method and limits |
| --- | --- |
| `indeed` | Pinned JobSpy adapter for Morocco, at most two pages per query. Undocumented upstream endpoints can change or block access. |
| `linkedin-jobs` | Public guest job cards, at most two pages per query. HTTP 429 and unrelated results can occur. Full descriptions are fetched when preparing an application. |
| `linkedin-posts` | Exa discovery and public LinkedIn post enrichment, with up to six direct post fetches per run. Index coverage is partial; rate limits apply. Index dates alone do not establish publication dates. |

These sources provide best-effort coverage. A source failure does not discard usable results from the other sources. The CLI does not bypass login challenges or guarantee that every opportunity is found.

Collection exit codes are `0` for successful or valid empty searches, `3` for partial success, and `1` when all requested sources fail. Summaries report failures, duplicates, date exclusions and cap events.

## Review the queue

```sh
python main.py jobs list
python main.py jobs list --days 1 --source linkedin-posts
python main.py jobs list --all --status all
python main.py jobs show 42
```

Replace `42` with a real queue ID. `jobs show` displays source URLs, descriptions or labeled snippets, date evidence, fit reasons and available application contacts. Inspection works offline. Lists default to pending entries from the last seven dates, followed by unknown-date candidates.

## Prepare and send

```sh
# Generate a preview; no email is sent
python main.py apply 42

# Use a specific PDF and subject
python main.py apply 42 --resume /path/to/cv.pdf --subject "Candidature PFE"

# Enter or confirm the recipient, review, then confirm sending
python main.py apply 42 --send
```

Review the letter's factual claims and the recipient before confirming. If a listing only provides a website application link, follow that link for submission; the CLI does not fill the website form.

The original interactive flow also accepts pasted text or a URL:

```sh
python main.py --dry-run
python main.py
```

Finish multiline pasted input with `Ctrl-D`. Root options include `--dry-run`, `--subject`, `--resume`, and `--yes` / `-y`. The legacy `--yes` option skips the final sending confirmation.

### Delivery recovery

Saved opportunities use `pending`, `sending` and `sent` states to prevent concurrent sends of the same queue ID. If delivery becomes uncertain, automatic retry stops. Wait for the original process to finish and check Gmail Sent before reconciling:

```sh
python main.py jobs resolve-send 42 --as sent
# Only if you have confirmed that delivery did not occur:
python main.py jobs resolve-send 42 --as pending
```

Successful sends append to `applications.jsonl` or the configured `LOG_PATH`.

## Development

```sh
python -m pip check
python -m unittest discover -s tests
python main.py --help
```

Offline tests use fixtures, temporary databases and mocked network, LLM and SMTP calls. Coverage includes source parsing, calendar boundaries, deduplication, send claims, CV selection and attachment consistency.

| Module | Responsibility |
| --- | --- |
| `main.py` | Commands, previews and sending flow. |
| `collectors.py`, `post_collector.py`, `collector_common.py` | Bounded source collection and parsing. |
| `opportunities.py` | Classification, identity and calendar rules. |
| `job_queue.py` | SQLite storage, deduplication and send state. |
| `resume.py`, `llm.py`, `github.py`, `emailer.py` | PDF loading, generation, project retrieval and email delivery. |

## Privacy and public sharing

Keep credentials, personal CVs, application logs and the opportunity database private. During generation, job text and the selected CV's extracted text are sent to your configured LLM endpoint. Collection does not send your CV to discovery providers.

`.env`, the default database, application logs and `.venv` are ignored by Git. Custom database or log paths need their own ignore rules. Ignoring a file does not remove copies already committed to Git history.

Before publishing this repository or a fork, inspect tracked PDFs and historical commits for personal information and credentials. Removing a CV from the latest commit alone does not remove its earlier versions. Choose an open-source license if you want to grant explicit reuse rights; public visibility alone does not supply a license.

# Job Apply CLI

Collect Moroccan PFE, internship and junior opportunities into a local SQLite queue. Review each source by ID, then generate a French cover letter using the selected PDF and GitHub projects.

## Setup

Use Python 3.12. Collection, queue inspection and help work immediately after installation.

```sh
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
```

For letter generation, configure an OpenAI-compatible endpoint and authenticate the `gh` CLI for the configured GitHub user. Copy `.env.example` to `.env` if creating a new configuration. Set `LLM_BASE_URL`, `LLM_MODEL`, `LLM_API_KEY` (if required) and `GITHUB_USERNAME`. For Gmail sending, set `GMAIL_ADDRESS` and `GMAIL_APP_PASSWORD`. The credential check happens after send confirmation.

## Collect and review

```sh
python main.py collect
python main.py collect --days 1
python main.py collect --days 14 --source indeed --source linkedin-posts
python main.py collect --source linkedin-jobs --query "stage PFE data" --limit-per-query 5
python main.py jobs list
python main.py jobs list --days 1 --source linkedin-posts
python main.py jobs list --all --status all
python main.py jobs show 42
```

The default window covers seven calendar dates in Africa/Casablanca, including today. Choose 1–30 days, 1–20 candidates per query (default 10), and up to four custom searches. Repeat `--source` to select sources. The default searches cover internships/PFE and junior roles in French and English. Ambiguous roles stay visible with fit evidence. Listings with unknown dates appear separately. First seen, publication and index dates are distinct.

| Source | Collection and limits |
| --- | --- |
| `indeed` | JobSpy 1.5.0 uses Indeed’s Morocco endpoint. Two pages per query. Stores the source timestamp and available description. The undocumented endpoint can change or block access. |
| `linkedin-jobs` | Public LinkedIn guest cards, two pages per query. Broad provider filters can return unrelated cards. The CLI checks local dates and records location and role evidence. It requests the full description when you apply to a card. |
| `linkedin-posts` | Public Exa MCP searches with and without a publication-date hint. Indexed snippets can be incomplete or delayed. Up to six distinct post pages per run supply primary-post metadata. Index dates alone leave publication unknown. The hosted service supports keyless search with a free rate limit. Set `EXA_API_KEY` for authenticated use. [Exa MCP documentation](https://exa.ai/docs/get-started/exa-mcp) |

Collection reports each source, retains usable partial results and returns 0 for successful or empty searches, 3 for partial success, or 1 if every source fails. The truncated counter records cap events, including searches that reached the requested candidate limit. A block stops further requests to the affected service. Stable source identities and explicit role-specific application references group records. Shared titles, generic career pages and contact addresses alone leave separate queue IDs.

SQLite defaults to `job-apply.sqlite3` beside `main.py`. Override with `JOB_APPLY_DB`. Collection runs, original URLs, snippets, date evidence, discovery terms and send state stay local. `jobs list` defaults to pending entries. Select `--status pending|sending|sent|all` or `--all` for all stored dates.

## Preview or send

```sh
python main.py apply 42
python main.py apply 42 --resume /path/to/cv.pdf --subject "Candidature PFE"
python main.py apply 42 --send
python main.py --dry-run
python main.py
```

A collected application defaults to preview and can have a blank recipient. When a full description is unavailable, review the excerpt or paste the complete listing. For a collected send, enter or confirm one recipient and confirm the final preview. Application links are available in `jobs show` for manual submission.

The bare command still accepts pasted text or a URL, prompts for the recipient, and previews the email. Its `--dry-run`, `--yes`/`-y`, `--subject` and `--resume` options remain available. Legacy `--yes` skips its final send confirmation.

Before generation the CLI selects `cv/CV2.pdf` for AI/data, `cv/CV3.pdf` for software/development, or `cv/CV1.pdf` for mixed or unclear roles. `--resume` selects the supplied file. Text extraction and attachment use the same in-memory PDF snapshot. `pdftotext` is preferred when installed, with a Python PDF reader fallback. An explicit subject is preserved in the preview and message.

Confirmed queue sends claim the ID before SMTP. A definite pre-delivery failure releases it. After an interrupted or uncertain send, wait for the original command to stop and check Gmail Sent. Resolve the ID according to the observed outcome.

```sh
python main.py jobs resolve-send 42 --as sent
# If delivery did not occur
python main.py jobs resolve-send 42 --as pending
```

Successful sends append to `applications.jsonl` or `LOG_PATH`. Collected applications include their queue ID and source URL.

## Offline verification

```sh
python -m pip check
python -m unittest discover -s tests
```

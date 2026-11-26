# Job Apply CLI

Generate a French cover letter from a job post and send it by email, using your resume and GitHub projects.

## Setup

```bash
cd /home/sohaibbkt/dev/job-apply
pip install -r requirements.txt
# edit .env if needed (already filled)
```

## Usage

```bash
python main.py
```

Follow the prompts: paste the job description (or a URL), confirm the recruiter email, review the preview, confirm send.

Options:

- `--dry-run` — generate and preview, never send.
- `--yes` / `-y` — skip the confirmation prompt.
- `--subject "..."` — override the email subject.
- `--resume /path/to/cv.pdf` — use a different resume.

## Notes

- LLM: Groq (OpenAI-compatible) using `openai/gpt-oss-120b`. Change `LLM_BASE_URL`/`LLM_MODEL`/`LLM_API_KEY` in `.env` to use any OpenAI-compatible endpoint (e.g., Ollama, OpenAI).
- Sending: Gmail SMTP with an app password (2-step verification required).
- Logs: `applications.jsonl` in this folder.
- Secrets live in `.env` (gitignored).

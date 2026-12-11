import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")
LLM_BASE_URL = os.getenv("LLM_BASE_URL", "https://api.groq.com/openai/v1")
LLM_MODEL = os.getenv("LLM_MODEL", "openai/gpt-oss-120b")
LLM_API_KEY = os.getenv("LLM_API_KEY", "")
GITHUB_USERNAME = os.getenv("GITHUB_USERNAME", "sohaib-bkt")
LOG_PATH = Path(os.getenv("LOG_PATH", ROOT / "applications.jsonl"))


def queue_path():
    return Path(os.getenv("JOB_APPLY_DB", ROOT / "job-apply.sqlite3")).expanduser()


def gmail_credentials():
    address = os.getenv("GMAIL_ADDRESS")
    password = os.getenv("GMAIL_APP_PASSWORD")
    if not address or not password:
        raise ValueError("Set GMAIL_ADDRESS and GMAIL_APP_PASSWORD in .env to send.")
    return address, password.replace(" ", "")

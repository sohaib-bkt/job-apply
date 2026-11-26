import os
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()

def _get(key, default=None, required=False):
    v = os.getenv(key, default)
    if required and not v:
        raise SystemExit(f"Missing required env var: {key} (set in .env)")
    return v

GMAIL_ADDRESS = _get("GMAIL_ADDRESS", required=True)
GMAIL_APP_PASSWORD = _get("GMAIL_APP_PASSWORD", required=True)
LLM_BASE_URL = _get("LLM_BASE_URL", "https://api.groq.com/openai/v1")
LLM_MODEL = _get("LLM_MODEL", "openai/gpt-oss-120b")
LLM_API_KEY = _get("LLM_API_KEY", "")
GITHUB_USERNAME = _get("GITHUB_USERNAME", "sohaib-bkt")
RESUME_PATH = Path(_get("RESUME_PATH", "/home/sohaibbkt/Downloads/cv1-1.pdf"))
LOG_PATH = Path(_get("LOG_PATH", str(Path(__file__).parent / "applications.jsonl")))

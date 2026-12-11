import re
import requests
from bs4 import BeautifulSoup

from collector_common import MAX_HTML, SourceError, access_gate, bounded_bytes

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")

def fetch_job_text(url):
    with requests.get(url, timeout=(3, 12), stream=True, headers={"User-Agent": "Mozilla/5.0"}) as response:
        response.raise_for_status()
        soup = BeautifulSoup(bounded_bytes(response, MAX_HTML), "html.parser")
    if access_gate(soup):
        raise SourceError("The posting requires sign-in or verification. Paste its description instead.")
    for tag in soup(["script", "style", "nav", "footer", "header", "aside"]):
        tag.decompose()
    node = soup.find("main") or soup.find("article") or soup.body
    text = node.get_text("\n", strip=True) if node else soup.get_text("\n", strip=True)
    lines = [ln.strip() for ln in text.splitlines()]
    lines = [ln for ln in lines if ln]
    text = "\n".join(lines)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text[:4000]

def extract_email(text):
    m = EMAIL_RE.search(text)
    return m.group(0) if m else None

import re
from collections import Counter
from dataclasses import dataclass, field
from urllib.parse import urljoin, urlsplit

import requests
from bs4 import BeautifulSoup

from opportunities import Observation, on_host

MAX_CONTENT = 24000
MAX_HTML = 2_000_000


class SourceError(Exception):
    def __init__(self, reason, stop=False):
        super().__init__(reason)
        self.stop = stop


def provider_error(err):
    """Map remote errors to bounded diagnostics without echoing provider payloads."""
    if isinstance(err, SourceError):
        return err
    if isinstance(err, BaseExceptionGroup):
        causes = [provider_error(e) for e in err.exceptions]
        return next((e for e in causes if e.stop), causes[0])
    message = str(err).lower()
    status = re.search(r"\b(401|403|404|410|429|5\d\d)\b", message)
    if status:
        code = int(status[1])
        return SourceError(f"HTTP {code}", code in (401, 403, 429))
    if "rate limit" in message or "rate_limit" in message:
        return SourceError("provider rate limit", True)
    if "timeout" in message or "timed out" in message or isinstance(err, TimeoutError):
        return SourceError("provider timeout")
    return SourceError("provider request or response format failed")


@dataclass
class Batch:
    source: str
    rows: list[Observation] = field(default_factory=list)
    counts: Counter = field(default_factory=Counter)
    errors: list[str] = field(default_factory=list)
    complete_queries: int = 0

    def problem(self, err):
        msg = str(provider_error(err))
        if msg not in self.errors:
            self.errors.append(msg)

    def summary(self):
        if self.errors:
            status = "partial" if self.rows or self.complete_queries else "failed"
        else:
            status = "ok" if self.rows or self.counts["out-of-scope"] else "empty"
        names = ("found", "new", "updated/duplicate", "out-of-window", "out-of-scope", "unknown-date", "truncated")
        return {"status": status, **{k: self.counts[k] for k in names}, "messages": self.errors}


def access_gate(soup):
    title = soup.title.get_text(strip=True).lower() if soup.title else ""
    if soup.select_one("#challenge-form, #captcha-internal") or re.match(
            r"(?:sign in|linkedin login|security verification|authwall)", title):
        return True
    if not soup.select_one('form[action*="login-submit"]'):
        return False
    public_content = soup.select_one(".base-card, .show-more-less-html__markup, main article.main-feed-activity-card")
    return not public_content and not any("SocialMediaPosting" in (script.string or "")
                                          for script in soup.select('script[type="application/ld+json"]'))


def bounded_bytes(response, maximum):
    data = bytearray()
    for part in response.iter_content(32768):
        if len(data) + len(part) > maximum:
            raise SourceError("response exceeded size limit")
        data.extend(part)
    return bytes(data)


def linkedin_page(url, params=None):
    for _ in range(4):
        split = urlsplit(url)
        if split.scheme != "https" or not on_host(split.hostname or "", "linkedin.com"):
            raise SourceError("unexpected redirect destination")
        if re.match(r"/(?:authwall|login|uas/login|checkpoint|challenge|signup)(?:/|$)", split.path, re.I):
            raise SourceError("LinkedIn login or challenge", True)
        with requests.get(url, params=params, stream=True, allow_redirects=False, timeout=(3, 12),
                          headers={"User-Agent": "Mozilla/5.0", "Accept-Language": "en"}) as response:
            if response.is_redirect:
                url = urljoin(response.url, response.headers["Location"])
                params = None
                continue
            if response.status_code != 200:
                raise SourceError(f"HTTP {response.status_code}", response.status_code in (401, 403, 429))
            html = bounded_bytes(response, MAX_HTML).decode("utf-8", errors="replace")
            soup = BeautifulSoup(html, "html.parser")
            if access_gate(soup):
                raise SourceError("LinkedIn login or challenge", True)
            return soup, response.url
    raise SourceError("too many redirects")


def node_text(node, selector):
    element = node.select_one(selector)
    return element.get_text(" ", strip=True) if element else ""

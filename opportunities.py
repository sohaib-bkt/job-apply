"""Shared calendar, source evidence, identity and fit rules."""
import math
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from zoneinfo import ZoneInfo

CASABLANCA = ZoneInfo("Africa/Casablanca")
SOURCES = ("indeed", "linkedin-jobs", "linkedin-posts")
LEVEL = {"card": 0, "snippet": 1, "description": 2}
PRECISION = {"unknown": 0, "day": 1, "instant": 2}


@dataclass(frozen=True)
class Window:
    now: datetime
    days: int

    def __post_init__(self):
        if self.now.utcoffset() is None or not 1 <= self.days <= 30:
            raise ValueError("Expected an aware clock and 1–30 calendar days.")

    @property
    def today(self):
        return self.now.astimezone(CASABLANCA).date()

    @property
    def first(self):
        return self.today - timedelta(days=self.days - 1)

    @property
    def start(self):
        return datetime.combine(self.first, time.min, CASABLANCA).astimezone(UTC)

    @property
    def elapsed(self):
        return (self.now - self.start).total_seconds()

    def verified_day(self, published):
        if published.day > self.today.isoformat():
            return ""
        if published.utc and datetime.fromisoformat(published.utc) > self.now:
            return ""
        return published.day

    @property
    def indeed_hours(self):
        return math.ceil(self.elapsed / 3600) + 1

    @property
    def linkedin_bucket(self):
        return next((s for s in (86400, 604800) if s >= self.elapsed), 2592000)


@dataclass(frozen=True)
class Publication:
    raw: str = ""
    evidence: str = ""
    precision: str = "unknown"
    day: str = ""
    utc: str = ""


def publication(raw, evidence, now):
    value = str(raw) if raw is not None else ""
    try:
        if evidence == "dateOnIndeed":
            if type(raw) is not int or raw <= 0:
                raise ValueError
            stamp = datetime.fromtimestamp(raw / 1000, UTC)
        elif re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            day = date.fromisoformat(value)
            if day <= now.astimezone(CASABLANCA).date():
                return Publication(value, evidence, "day", value)
            raise ValueError
        else:
            stamp = datetime.fromisoformat(value)
        if stamp.tzinfo and stamp <= now:
            return Publication(value, evidence, "instant",
                               stamp.astimezone(CASABLANCA).date().isoformat(),
                               stamp.astimezone(UTC).isoformat())
    except (ValueError, OverflowError, OSError):
        pass
    return Publication(value, evidence)


def folded(text):
    return "".join(c for c in unicodedata.normalize("NFKD", text.casefold())
                   if not unicodedata.combining(c)).replace("’", "'")


def words(pattern, text):
    return re.search(r"\b(?:" + pattern + r")\b", folded(text))


AI = r"ai|ia|data|donnees|bi|analytics|ml|machine learning|deep learning|gen[ -]?ai|computer vision|vision par ordinateur|intelligence artificielle|artificial intelligence|nlp"
DEV = r"software|logiciels?|developpeu[rs]\w*|developpement (?:web|logiciel|mobile)|developers?|web|mobile|front[ -]?end|back[ -]?end|full[ -]?stack|qa|devops|cloud|genie logiciel"
PFE = r"pfe|(?:stage[s]? de )?fin d[' ]etudes"
INTERN = r"stag(?:es?|iaires?)|intern(?:ship)?s?"
ENTRY = r"juniors?|entry[ -]level|debutant\w*|(?:fresh |new )?graduates?"
MOROCCO = r"maroc\w*|morocc\w*|casablanca|rabat|sale|kenitra|tanger|tangier|fes|marrake(?:ch|sh)|agadir|meknes|oujda|tetouan|mohammedia|benguerir|laayoune"
HIRING = r"recrut\w*|hiring|we (?:are looking for|seek)|nous recherchons|offres?|postuler|postulez|candidatures?|envoyez|apply now|vacanc(?:y|ies)|open positions?"
SEEKING = r"je (?:suis a la recherche|recherche|cherche)|a la recherche d'un stage|i(?: am|'m) (?:seeking|looking for)|seeking an internship"
FOREIGN = r"france|paris|tunisi[ae]|algeri[ae]|canada|united states|usa|egypt|india|belgique|germany|spain|uae"
MULTIPLE = (r"plusieurs (?:postes|profils|offres|stages)|multiple (?:roles|positions|openings)|"
            r"differents profils|(?:[2-9]|plusieurs) (?:roles|postes|positions)|(?:postes|roles) (?:a pourvoir|available)")


def domain_for(title, description=""):
    for text in (title, description):
        ai, dev = words(AI, text), words(DEV, text)
        if ai or dev:
            return "both" if ai and dev else "ai" if ai else "dev"
    return "unknown"


def clean_url(url):
    try:
        u = urlsplit(url)
        if u.scheme not in ("http", "https") or not u.hostname or u.username or u.password:
            return ""
        query = [(k, v) for k, v in parse_qsl(u.query, keep_blank_values=True)
                 if not k.lower().startswith("utm_") and k.lower() not in
                 {"trk", "trackingid", "refid", "originalsubdomain", "lipi", "fbclid"}]
        return urlunsplit((u.scheme, u.netloc.lower(), u.path.rstrip("/"), urlencode(sorted(query)), ""))
    except ValueError:
        return ""


def on_host(host, base):
    return host == base or host.endswith("." + base)


def board_key(url):
    u = urlsplit(clean_url(url))
    host = u.hostname or ""
    if on_host(host, "linkedin.com") and (m := re.fullmatch(r"/jobs/view/(?:[^/]*-)?(\d+)", u.path)):
        return "linkedin-jobs", m[1]
    if on_host(host, "indeed.com") and u.path == "/viewjob":
        jk = dict(parse_qsl(u.query)).get("jk", "")
        if re.fullmatch("[a-zA-Z0-9_-]+", jk):
            return "indeed", jk
    return None


def post_key(url):
    canonical = clean_url(url)
    u = urlsplit(canonical)
    if u.scheme != "https" or not on_host(u.hostname or "", "linkedin.com"):
        return None
    feed = re.fullmatch(r"/feed/update/urn:li:(activity|share|ugcPost):(\d+)", u.path)
    if feed:
        return f"{feed[1]}:{feed[2]}", "https://www.linkedin.com" + u.path
    if re.fullmatch(r"/posts/[^/]+", u.path):
        m = re.search(r"[-_](activity|share|ugcPost)-(\d+)(?:-|$)", u.path)
        canonical = urlunsplit(("https", "www.linkedin.com", u.path, u.query if not m else "", ""))
        key = f"{m[1]}:{m[2]}" if m else canonical
        return key, canonical
    return None


def precise_reference(url):
    """Restrict automatic joins to specific posting IDs and identifiable ATS routes."""
    if key := board_key(url):
        return ":".join(key)
    url = clean_url(url)
    u = urlsplit(url)
    host = u.hostname or ""
    if any(on_host(host, domain) for domain in
           ("linkedin.com", "indeed.com", "lnkd.in", "bit.ly", "tinyurl.com", "forms.gle", "docs.google.com")):
        return ""
    if re.search(r"/(?:jobs?|careers?|positions?|requisitions?|offres?)/(?:[^/]+/)*[^/]*\d[\w-]*(?:/apply)?$", u.path, re.I):
        return url
    if on_host(host, "jobs.lever.co") and re.fullmatch(r"/[^/]+/[0-9a-fA-F-]{36}(?:/apply)?", u.path):
        return url
    params = dict(parse_qsl(u.query))
    if any(re.fullmatch(r"\d+", params.get(k, "")) for k in ("gh_jid", "jobId", "job_id", "requisitionId")):
        return url
    return ""


@dataclass
class Observation:
    source: str
    key: str
    original: str
    canonical: str
    title: str
    provider: str
    company: str = ""
    author: str = ""
    location: str = ""
    content: str = ""
    level: str = "card"
    contact: str = ""
    apply_url: str = ""
    field_type: str = ""
    index_hint: str = ""
    diagnostic: str = ""
    queries: list[str] = field(default_factory=list)
    published: Publication = field(default_factory=Publication)

    def references(self):
        refs = set()
        if self.source != "linkedin-posts":
            refs.add(f"{self.source}:{self.key}")
        if not words(MULTIPLE, self.title + " " + self.content):
            if ref := precise_reference(self.apply_url):
                refs.add(ref)
        return refs


@dataclass(frozen=True)
class Fit:
    kind: str
    domain: str
    score: int
    reasons: str
    exclude: bool


def classify(row):
    text = f"{row.title} {row.content}"
    kind = "unknown"
    for section in (row.title + " " + row.field_type, row.content):
        for name, pattern in (("pfe", PFE), ("internship", INTERN), ("entry", ENTRY)):
            if words(pattern, section):
                kind = name
                break
        if kind != "unknown":
            break
    if kind == "internship" and words(PFE, row.content):
        kind = "pfe"
    domain = domain_for(row.title, row.content)
    post = row.source == "linkedin-posts"
    geo = words(MOROCCO, row.location or (text if post else ""))
    foreign = words(FOREIGN, row.location) or (post and words(
        r"(?:based in|poste (?:base )?a|location|lieu|uniquement en)\s*[:\-]?\s*(?:" + FOREIGN + ")", text))
    hiring = words(HIRING, text)
    reasons = [f"level {kind}", f"domain {domain}",
               "Moroccan location" if geo else "geography uncertain" if post else "Morocco board search only"]
    exclude = False
    if foreign and not geo:
        reasons.append("explicit foreign location")
        exclude = True
    employer_voice = words(r"nous recrutons|we.re hiring|we are hiring|we are recruiting|nous recherchons|postule[rz]", text)
    if post and words(SEEKING, text) and not employer_voice:
        reasons.append("candidate seeking work")
        exclude = True
    if kind == "unknown" and words(r"senior|seniors|directeur|director|principal|head of", row.title):
        kind = "other"
        reasons.append("explicit senior role")
        exclude = True
    if post:
        reasons.append("recruitment cue" if hiring else "hiring intent uncertain")
    if words(MULTIPLE, text):
        reasons.append("multiple roles, review")
    score = (4 if kind in ("pfe", "internship", "entry") else 0) + 2 * (domain != "unknown")
    score += 2 * bool(geo) + (not post or bool(hiring))
    return Fit(kind, domain, score, ", ".join(reasons), exclude)

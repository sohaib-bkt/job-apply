"""Discover public recruitment posts through Exa and verify the primary LinkedIn post."""
import asyncio
import json
import os
import re
from dataclasses import replace

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from collector_common import MAX_CONTENT, SourceError, linkedin_page, provider_error
from opportunities import HIRING, MOROCCO, Observation, board_key, classify, clean_url, post_key, publication, words
from scraper import extract_email

EXA = "https://mcp.exa.ai/mcp?tools=web_search_advanced_exa"
POST_QUERIES = ("offre recrutement stage PFE stagiaire internship IA data développement logiciel",
                "recrutement junior débutant fresh graduate entry level data software développeur")
GEOGRAPHY = "Maroc Morocco Casablanca Rabat Tanger Marrakech"
DOMAINS = ["linkedin.com/posts", "*.linkedin.com/posts", "linkedin.com/feed/update", "*.linkedin.com/feed/update"]


def application_url(text):
    # A single explicitly labeled submission destination. Ignore arbitrary links in a post.
    matches = re.findall(
        r"(?:postule[rz]|candidat(?:ure|er)|apply|application (?:link|url)|lien de l.offre)"
        r"[^\n:.!?]{0,55}\s*[:：]?\s*(https?://[^\s<>]+)", text, re.I)
    urls = {clean_url(url.rstrip(".,);]")) for url in matches}
    if not urls and words(HIRING, text):
        # A single direct job link in an announcement can identify the advertised role.
        links = (url.rstrip(".,);]") for url in re.findall(r"https?://[^\s<>]+", text))
        urls = {clean_url(url) for url in links if board_key(url)}
    return urls.pop() if len(urls) == 1 else ""


def exa_results(response):
    if response.isError:
        raise provider_error(" ".join(b.text[:500] for b in response.content if b.type == "text"))
    for block in response.content:
        if block.type != "text" or len(block.text) > 1_000_000:
            continue
        try:
            obj = json.loads(block.text)
        except ValueError:
            continue
        if isinstance(obj, dict) and isinstance(obj.get("results"), list):
            return obj["results"]
    raise SourceError("unrecognized Exa search response")


def indexed_row(result, query):
    if not isinstance(result, dict) or not isinstance(result.get("url"), str):
        return None
    url = result["url"]
    identity = post_key(url)
    if not identity:
        return None

    def string(key, limit):
        value = result.get(key)
        return value[:limit].strip() if isinstance(value, str) else ""

    text = string("text", 1500)
    title = string("title", 300) or (text.splitlines() or ["LinkedIn post"])[0][:160]
    return Observation("linkedin-posts", identity[0], url, identity[1], title, "Exa / LinkedIn",
                       author=string("author", 240), content=text, level="snippet",
                       contact=extract_email(text) or "", apply_url=application_url(text),
                       queries=[query], index_hint=string("publishedDate", 80))


async def discover(session, batch, queries, win, limit, candidates):
    for query in queries or POST_QUERIES:
        keys = set()
        for filtered in (True, False):
            args = {"query": f"{query} {GEOGRAPHY}", "includeDomains": DOMAINS,
                    "numResults": limit, "textMaxCharacters": 1500}
            if filtered:
                args["startPublishedDate"] = win.start.isoformat()
            try:
                response = await session.call_tool("web_search_advanced_exa", args)
                rows = exa_results(response)
            except Exception as err:
                issue = provider_error(err)
                batch.problem(issue)
                if issue.stop:
                    return
                continue
            if len(rows) >= limit:
                batch.counts["truncated"] += 1
            valid_format = not rows
            for raw in rows[:limit]:
                if not isinstance(raw, dict) or not isinstance(raw.get("url"), str) or not raw["url"].strip():
                    batch.problem(SourceError("malformed Exa result records"))
                    continue
                valid_format = True
                row = indexed_row(raw, query)
                if not row:
                    batch.counts["out-of-scope"] += 1
                    continue
                if row.key not in keys and len(keys) >= limit:
                    continue
                keys.add(row.key)
                existing = candidates.get(row.key)
                if existing:
                    preferred = max((existing, row), key=lambda r: (len(r.content), r.title))
                    row = replace(preferred, queries=sorted(set(existing.queries + row.queries)),
                                  index_hint=preferred.index_hint or existing.index_hint or row.index_hint)
                candidates[row.key] = row
            batch.complete_queries += int(valid_format)


async def search(batch, queries, win, limit, candidates):
    headers = {"x-api-key": os.environ["EXA_API_KEY"]} if os.getenv("EXA_API_KEY") else {}
    async with asyncio.timeout(75), httpx.AsyncClient(headers=headers, timeout=httpx.Timeout(15, connect=3)) as client:
        async with streamable_http_client(EXA, http_client=client) as (reader, writer, _):
            async with ClientSession(reader, writer) as session:
                await session.initialize()
                await discover(session, batch, queries, win, limit, candidates)


def primary_post(soup, key):
    def objects(value):
        if isinstance(value, list):
            for item in value:
                yield from objects(item)
        elif isinstance(value, dict):
            yield value
            if "@graph" in value:
                yield from objects(value["@graph"])
            if isinstance(value.get("mainEntity"), dict):
                yield value["mainEntity"]

    for script in soup.select('script[type="application/ld+json"]'):
        try:
            nodes = objects(json.loads(script.string or ""))
            for node in nodes:
                types = node.get("@type")
                if "SocialMediaPosting" not in (types if isinstance(types, list) else [types]):
                    continue
                for field in ("url", "@id", "identifier", "mainEntityOfPage"):
                    value = node.get(field)
                    if isinstance(value, dict):
                        value = value.get("@id") or value.get("url") or value.get("value")
                    if isinstance(value, str) and (value == "urn:li:" + key or
                                                    (post_key(value) or (None,))[0] == key):
                        return node
        except (ValueError, RecursionError):
            continue
    return {}


def enrich_post(row, now):
    soup, final = linkedin_page(row.original)
    if (post_key(final) or (None,))[0] != row.key:
        raise SourceError("post redirect identity mismatch")
    node = primary_post(soup, row.key)
    body = node.get("articleBody")
    authoritative = isinstance(body, str) and bool(body.strip())
    if not authoritative:
        main_text = soup.select_one("main article.main-feed-activity-card .main-feed-activity-card__commentary")
        og = soup.select_one('meta[property="og:description"]')
        body = main_text.get_text("\n", strip=True) if main_text else og.get("content", "") if og else ""
        if not body and not node:
            raise SourceError("unrecognized LinkedIn post page")
    body = (body or row.content)[:MAX_CONTENT]
    author = node.get("author")
    author = author.get("name") if isinstance(author, dict) else author
    location = words(MOROCCO, body)
    headline = node.get("headline")
    title = headline[:300].strip() if isinstance(headline, str) and headline.strip() else row.title
    return replace(row, title=title, content=body, level="description" if authoritative else "snippet",
                   author=author if isinstance(author, str) else row.author,
                   location=location.group().title() if location else "",
                   contact=extract_email(body) or row.contact, apply_url=application_url(body) or row.apply_url,
                   published=publication(node.get("datePublished"), "LinkedIn SocialMediaPosting.datePublished", now),
                   diagnostic="" if node else "primary post metadata unavailable")


def collect_posts(batch, queries, win, limit, queue):
    candidates = {}
    try:
        asyncio.run(search(batch, queries, win, limit, candidates))
    except Exception as err:
        batch.problem(err)
    batch.counts["found"] += len(candidates)

    def priority(row):
        hint = publication(row.index_hint, "index hint", win.now)
        inside = bool(hint.day and hint.day >= win.first.isoformat())
        old = queue.source(row.source, row.key)
        needs_detail = not old or json.loads(old["data"])["level"] != "description"
        return inside, bool(words(HIRING, row.content + " " + row.title)), needs_detail, classify(row).score

    stopped = False
    attempts = 0
    for row in sorted(candidates.values(), key=priority, reverse=True):
        if stopped or attempts >= 6:
            reason = "direct access stopped" if stopped else "six-post enrichment limit"
            row.diagnostic = reason
            batch.counts["truncated"] += 1
        else:
            attempts += 1
            try:
                row = enrich_post(row, win.now)
            except Exception as err:
                issue = provider_error(err)
                batch.problem(issue)
                row.diagnostic = str(issue)
                stopped = issue.stop
        batch.rows.append(row)

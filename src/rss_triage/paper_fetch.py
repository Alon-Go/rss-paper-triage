"""Best-effort full-text fetch for one paper's URL, cached in feed_entries.db
so Stages 3-5 never re-fetch the same paper twice.

Most target journals (Science, Nature, PNAS, APA titles, Elsevier, ...) are
paywalled, so a real full-text fetch is expected to fail often -- that's
normal, not a bug. The RSS/OpenAlex abstract already on file in
feed_entries.db is the guaranteed fallback.

Kept as its own module, separate from any one stage, since caching fetched
text is useful to all three LLM stages (haiku_filter, sonnet_prioritize,
opus_digest) — whichever stage touches a paper first pays the fetch cost, the
rest reuse the cached row.
"""
from __future__ import annotations

import re
import sqlite3

import requests
import trafilatura

from . import config

FETCH_TIMEOUT_S = 12
MIN_TEXT_LEN = 500  # below this, treat as a paywall/cookie-wall landing page, not a real article
MIN_ABSTRACT_LEN = 200

_TAG_RE = re.compile(r"<[^>]+>")
# Bibliographic blurbs some publishers put where the abstract should be (ScienceDirect, Nature ToC, ...)
_STUB_RE = re.compile(r"^\s*(publication date:|source:|volume \d|journal name:|author\(s\):|\w+ \d{4}, volume)", re.I)


def real_abstract(*texts: str | None) -> str:
    """The longest of `texts` that looks like a real abstract (HTML stripped, not a
    publisher stub, at least MIN_ABSTRACT_LEN chars), or "" if none does."""
    best = ""
    for t in texts:
        clean = re.sub(r"\s+", " ", _TAG_RE.sub(" ", t or "")).strip()
        if len(clean) >= MIN_ABSTRACT_LEN and not _STUB_RE.match(clean) and len(clean) > len(best):
            best = clean
    return best


def fetch_full_text(link: str) -> str | None:
    """Returns extracted article text, or None if the link is missing, the
    request fails/times out, or the extracted text is too short to be a real
    article body."""
    if not link:
        return None
    try:
        resp = requests.get(link, headers={"User-Agent": config.USER_AGENT}, timeout=FETCH_TIMEOUT_S)
        resp.raise_for_status()
    except requests.RequestException:
        return None
    text = trafilatura.extract(resp.text)
    if not text or len(text) < MIN_TEXT_LEN:
        return None
    return text.strip()


def get_best_text(link: str, abstract: str) -> tuple[str, str]:
    """(text, source_label) -- tries a real full-text fetch first, falls back
    to the RSS/OpenAlex abstract already on file. source_label is
    "full_text" or "abstract_fallback", so callers/readers can tell which
    one they're looking at."""
    full = fetch_full_text(link)
    if full:
        return full, "full_text"
    return (abstract or "").strip(), "abstract_fallback"


def get_cached_text(conn: sqlite3.Connection, journal: str, entry_id: str) -> tuple[str, str] | tuple[None, None]:
    row = conn.execute(
        "SELECT full_text, full_text_source FROM entries WHERE journal = ? AND entry_id = ?",
        (journal, entry_id),
    ).fetchone()
    if row and row[0]:
        return row[0], row[1]
    return None, None


def cache_text(conn: sqlite3.Connection, journal: str, entry_id: str, text: str, source_label: str) -> None:
    if not text:
        return
    conn.execute(
        "UPDATE entries SET full_text = ?, full_text_source = ? WHERE journal = ? AND entry_id = ?",
        (text, source_label, journal, entry_id),
    )
    conn.commit()


def get_or_fetch_text(conn: sqlite3.Connection, journal: str, entry_id: str, link: str, abstract: str) -> tuple[str, str]:
    """Cache-first paper text lookup: reuses a previously fetched/cached row,
    otherwise fetches (or falls back to the abstract) and caches the result
    before returning it, so no other stage re-fetches this paper."""
    cached_text, cached_source = get_cached_text(conn, journal, entry_id)
    if cached_text:
        return cached_text, cached_source
    text, source_label = get_best_text(link, abstract)
    cache_text(conn, journal, entry_id, text, source_label)
    return text, source_label

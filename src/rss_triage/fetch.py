#!/usr/bin/env python3
"""Pull new entries from journal RSS/Atom feeds into a local SQLite store.

Free by design: uses feedparser + stdlib (urllib, sqlite3) plus one optional
free, keyless enrichment call to the OpenAlex API (per DOI) for topic/keyword/
abstract data that journal ToC RSS feeds almost never include themselves. No
paid API calls, no rate-limited third-party service. Safe to run as often as
you like (e.g. from a scheduled task).

Usage:
    rss-triage fetch                     # fetch all verified feeds
    rss-triage fetch --include-unverified
    rss-triage fetch --digest            # also write a markdown digest of new items
    rss-triage fetch --journal "Nature"  # fetch a single journal by name
    rss-triage fetch --no-enrich         # skip the OpenAlex lookup, RSS fields only (faster)
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sqlite3
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

if sys.platform == "win32":
    # Windows consoles default to cp1252, which chokes on em-dashes and
    # accented author/journal names that show up in real feed data.
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")

import feedparser

from . import config

OPENALEX_DELAY_SECONDS = 0.12  # ~8 req/sec, well under OpenAlex's polite-pool limits

DOI_RE = re.compile(r"10\.\d{4,9}/[^\s\"'<>]+")

SCHEMA = """
CREATE TABLE IF NOT EXISTS entries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    journal TEXT NOT NULL,
    issn TEXT,
    feed_url TEXT NOT NULL,
    entry_id TEXT NOT NULL,
    title TEXT,
    link TEXT,
    authors TEXT,
    published TEXT,
    summary TEXT,
    fetched_at TEXT NOT NULL,
    UNIQUE(journal, entry_id)
);
CREATE TABLE IF NOT EXISTS fetch_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    journal TEXT NOT NULL,
    feed_url TEXT NOT NULL,
    status TEXT NOT NULL,
    detail TEXT,
    new_entries INTEGER DEFAULT 0,
    fetched_at TEXT NOT NULL
);
"""

# Columns added after the initial release, applied via ALTER TABLE so existing
# databases upgrade in place without losing data.
ENRICHMENT_COLUMNS = {
    "doi": "TEXT",
    "topics": "TEXT",       # OpenAlex's ML-classified topic labels (not author keywords)
    "keywords": "TEXT",     # OpenAlex's ML-extracted concept phrases (noisy, best-effort)
    "abstract": "TEXT",     # real abstract text when available from RSS or OpenAlex; else blank
    "full_text": "TEXT",           # best-effort full-text fetch, cached by paper_fetch.py (Stage 3-5)
    "full_text_source": "TEXT",    # "full_text" or "abstract_fallback" — see paper_fetch.py
}


def load_feeds(config_path: Path) -> dict:
    with config_path.open("r", encoding="utf-8") as f:
        return json.load(f)


def ensure_columns(conn: sqlite3.Connection) -> None:
    existing = {row[1] for row in conn.execute("PRAGMA table_info(entries)")}
    for col, typ in ENRICHMENT_COLUMNS.items():
        if col not in existing:
            conn.execute(f"ALTER TABLE entries ADD COLUMN {col} {typ}")
    conn.commit()


def get_db(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.executescript(SCHEMA)
    ensure_columns(conn)
    return conn


def entry_identity(entry: dict) -> str:
    """Stable ID for a feed entry: prefer guid/id, fall back to link, then a hash of title+published."""
    for key in ("id", "guid", "link"):
        val = entry.get(key)
        if val:
            return str(val)
    basis = f"{entry.get('title', '')}|{entry.get('published', '')}"
    return hashlib.sha256(basis.encode("utf-8")).hexdigest()


def extract_doi(entry: dict) -> str:
    """Best-effort DOI extraction. Not every publisher's RSS exposes one (e.g.
    Elsevier/ScienceDirect ToC feeds observed not to) — those entries just get
    no enrichment, which is a real coverage gap, not a bug."""
    v = entry.get("prism_doi")
    if v:
        return v.strip()
    for key in ("dc_identifier", "id", "link"):
        m = DOI_RE.search(entry.get(key, "") or "")
        if m:
            return m.group(0).rstrip(".,;)")
    return ""


def reconstruct_abstract(inverted_index: dict | None) -> str:
    if not inverted_index:
        return ""
    positions: dict[int, str] = {}
    for word, idxs in inverted_index.items():
        for i in idxs:
            positions[i] = word
    return " ".join(positions[i] for i in sorted(positions))


_openalex_cache: dict[str, dict] = {}
_openalex_blocked = False   # set on HTTP 429: stop calling OpenAlex for the rest of this run


def fetch_openalex(doi: str) -> dict | None:
    """OpenAlex topics/keywords and (when the publisher shares it) abstract for a DOI.
    DOI lookups are free. Returns None when the lookup FAILED (rate limit, server
    error, network) so the caller can retry on a later run instead of recording a
    miss; returns a dict (possibly empty fields) when OpenAlex answered."""
    global _openalex_blocked
    if doi in _openalex_cache:
        return _openalex_cache[doi]
    if _openalex_blocked:
        return None
    result = {"topics": "", "keywords": "", "abstract": ""}
    url = f"https://api.openalex.org/works/https://doi.org/{doi}"
    params = config.openalex_params()
    if params:
        url += "?" + urllib.parse.urlencode(params)
    try:
        req = urllib.request.Request(url, headers={"User-Agent": config.USER_AGENT})
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.load(resp)
        topics = [t.get("display_name", "") for t in data.get("topics", [])[:3]]
        keywords = [k.get("display_name", "") for k in data.get("keywords", [])[:8]]
        result["topics"] = ", ".join(t for t in topics if t)
        result["keywords"] = ", ".join(k for k in keywords if k)
        result["abstract"] = reconstruct_abstract(data.get("abstract_inverted_index"))
    except urllib.error.HTTPError as e:
        if e.code == 404:
            pass                      # OpenAlex doesn't know this DOI: a real miss
        else:
            if e.code == 429:
                _openalex_blocked = True
                print("  OpenAlex rate limit reached; skipping enrichment for the rest of this run "
                      "(set OPENALEX_API_KEY in .env for a budget of your own).")
            return None
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError):
        return None
    _openalex_cache[doi] = result
    time.sleep(OPENALEX_DELAY_SECONDS)
    return result


ARXIV_PREFIX = re.compile(r"^\s*arXiv:\S+\s+Announce Type:\s*\S+\s*Abstract:\s*", re.I)


def fetch_one(journal: str, meta: dict, conn: sqlite3.Connection, enrich: bool) -> tuple[str, int, str]:
    url = meta.get("rss_url")
    now = datetime.now(timezone.utc).isoformat()
    if not url:
        conn.execute(
            "INSERT INTO fetch_log (journal, feed_url, status, detail, fetched_at) VALUES (?,?,?,?,?)",
            (journal, "", "skipped", "no rss_url configured", now),
        )
        return ("skipped", 0, "no rss_url configured")

    parsed = feedparser.parse(url, agent=config.USER_AGENT)

    if parsed.get("bozo") and not parsed.get("entries"):
        detail = str(parsed.get("bozo_exception", "unknown parse error"))
        conn.execute(
            "INSERT INTO fetch_log (journal, feed_url, status, detail, fetched_at) VALUES (?,?,?,?,?)",
            (journal, url, "error", detail, now),
        )
        return ("error", 0, detail)

    new_count = 0
    for entry in parsed.get("entries", []):
        if str(entry.get("arxiv_announce_type", "")).startswith("replace"):
            continue   # arXiv revision of an old paper, not a new one
        eid = entry_identity(entry)
        authors = ", ".join(a.get("name", "") for a in entry.get("authors", [])) if entry.get("authors") else entry.get("author", "")
        rss_summary = ARXIV_PREFIX.sub("", entry.get("summary", ""))
        doi = extract_doi(entry)

        # Every run re-fetches each journal's whole current window (e.g.
        # Nature's latest ~75 items), not just new ones. Skip the OpenAlex
        # call for entries already enriched in a prior run — a non-empty
        # stored `doi` means enrichment was already attempted for this row.
        existing_doi = conn.execute(
            "SELECT doi FROM entries WHERE journal = ? AND entry_id = ?", (journal, eid)
        ).fetchone()
        already_attempted = bool(existing_doi and existing_doi[0])

        topics = keywords = ""
        abstract = rss_summary
        # RSS summaries under ~200 chars are almost always bare bibliographic
        # blurbs (volume/issue/page), not a real abstract — worth replacing.
        if enrich and doi and not already_attempted:
            enrichment = fetch_openalex(doi)
            if enrichment is None:
                doi = ""   # lookup failed: leave unmarked so a later run retries it
            else:
                topics = enrichment["topics"]
                keywords = enrichment["keywords"]
                if len(rss_summary) < 200 and enrichment["abstract"]:
                    abstract = enrichment["abstract"]

        cur = conn.execute(
            """
            INSERT OR IGNORE INTO entries
                (journal, issn, feed_url, entry_id, title, link, authors, published, summary,
                 fetched_at, doi, topics, keywords, abstract)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                journal,
                meta.get("issn", ""),
                url,
                eid,
                entry.get("title", ""),
                entry.get("link", ""),
                authors,
                entry.get("published", entry.get("updated", "")),
                rss_summary,
                now,
                doi,
                topics,
                keywords,
                abstract,
            ),
        )
        if cur.rowcount:
            new_count += 1
        else:
            # Already stored (e.g. from before enrichment existed, or from a
            # prior run without --no-enrich): backfill only fields still empty,
            # so re-running doesn't re-spend OpenAlex calls on rows already filled.
            conn.execute(
                """
                UPDATE entries SET
                    doi = CASE WHEN doi IS NULL OR doi = '' THEN ? ELSE doi END,
                    topics = CASE WHEN topics IS NULL OR topics = '' THEN ? ELSE topics END,
                    keywords = CASE WHEN keywords IS NULL OR keywords = '' THEN ? ELSE keywords END,
                    abstract = CASE WHEN abstract IS NULL OR abstract = '' THEN ? ELSE abstract END
                WHERE journal = ? AND entry_id = ?
                """,
                (doi, topics, keywords, abstract, journal, eid),
            )

    status = "ok"
    detail = f"{len(parsed.get('entries', []))} items in feed"
    conn.execute(
        "INSERT INTO fetch_log (journal, feed_url, status, detail, new_entries, fetched_at) VALUES (?,?,?,?,?,?)",
        (journal, url, status, detail, new_count, now),
    )
    return (status, new_count, detail)


def write_digest(conn: sqlite3.Connection, since_run_started: str, digest_dir: Path) -> Path | None:
    rows = conn.execute(
        """
        SELECT journal, title, link, authors, published, topics, keywords, abstract
        FROM entries
        WHERE fetched_at >= ?
        ORDER BY journal, published DESC
        """,
        (since_run_started,),
    ).fetchall()
    if not rows:
        return None
    digest_dir.mkdir(parents=True, exist_ok=True)
    out_path = digest_dir / f"new-entries-{datetime.now().strftime('%Y-%m-%d_%H%M%S')}.md"
    lines = [f"# New journal entries — {datetime.now().strftime('%Y-%m-%d %H:%M')}", ""]
    current_journal = None
    for journal, title, link, authors, published, topics, keywords, abstract in rows:
        if journal != current_journal:
            lines.append(f"\n## {journal}\n")
            current_journal = journal
        line = f"- [{title}]({link})"
        if authors:
            line += f" — {authors}"
        if published:
            line += f" ({published})"
        lines.append(line)
        if topics:
            lines.append(f"  - Topics: {topics}")
        if keywords:
            lines.append(f"  - Keywords: {keywords}")
        if abstract:
            snippet = abstract if len(abstract) <= 400 else abstract[:400].rsplit(" ", 1)[0] + "…"
            lines.append(f"  - Abstract: {snippet}")
    out_path.write_text("\n".join(lines), encoding="utf-8")
    return out_path


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--feeds-config", type=Path, default=None)
    parser.add_argument("--db", type=Path, default=None)
    parser.add_argument("--include-unverified", action="store_true",
                         help="Also attempt feeds marked verified:false in feeds.json")
    parser.add_argument("--journal", type=str, default=None,
                         help="Only fetch the named journal (exact match)")
    parser.add_argument("--digest", action="store_true",
                         help="Write a markdown digest of newly-added entries to data/digests/")
    parser.add_argument("--no-enrich", action="store_true",
                         help="Skip the free OpenAlex topic/keyword/abstract lookup (RSS fields only, faster)")


def run(args: argparse.Namespace) -> int:
    feeds_config = args.feeds_config or config.require_feeds_config()
    db_path = args.db or config.DB_PATH

    feeds = load_feeds(feeds_config)
    if args.journal:
        if args.journal not in feeds:
            print(f"Journal not found in config: {args.journal}", file=sys.stderr)
            return 1
        feeds = {args.journal: feeds[args.journal]}

    run_started = datetime.now(timezone.utc).isoformat()
    conn = get_db(db_path)
    enrich = not args.no_enrich

    total_new = 0
    ok_count = 0
    error_count = 0
    skipped_count = 0

    for journal, meta in feeds.items():
        # verified: false = publisher known to block bots; null/missing = not checked yet (fetched)
        if not args.include_unverified and meta.get("verified", True) is False:
            skipped_count += 1
            continue
        status, new_count, detail = fetch_one(journal, meta, conn, enrich)
        conn.commit()
        if status == "ok":
            ok_count += 1
            total_new += new_count
            marker = f"+{new_count} new" if new_count else "no new items"
            print(f"[ok]      {journal}: {marker}")
        elif status == "skipped":
            skipped_count += 1
            print(f"[skipped] {journal}: {detail}")
        else:
            error_count += 1
            print(f"[error]   {journal}: {detail}")

    print(
        f"\n{ok_count} fetched, {error_count} errored, {skipped_count} skipped "
        f"(unverified or no URL) — {total_new} new entries total."
    )

    if args.digest:
        out_path = write_digest(conn, run_started, config.DIGESTS_DIR)
        if out_path:
            print(f"Digest written: {out_path}")
        else:
            print("No new entries — no digest written.")

    conn.close()
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    add_arguments(parser)
    return run(parser.parse_args())


if __name__ == "__main__":
    raise SystemExit(main())

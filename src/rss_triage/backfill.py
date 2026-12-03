#!/usr/bin/env python3
"""Backfill enrichment (topics/keywords/abstract) for rows already stored in
feed_entries.db, via the free OpenAlex API.

`fetch.py` only re-visits whatever window a feed currently shows (e.g.
Nature's latest ~75 items) — older stored rows that have scrolled out of the
feed, or rows stored before enrichment existed, need this instead. Two modes,
both safely re-runnable (only touch rows not yet attempted / still missing a
real abstract):

    rss-triage backfill enrich              # topics/keywords/abstract via stored link/entry_id DOI extraction
    rss-triage backfill abstracts           # abstract-only, via DOI or title search (covers more rows, no topics/keywords)
    rss-triage backfill abstracts --limit 50 --dry-run
"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")

from . import config
from .fetch import DOI_RE, ensure_columns, fetch_openalex

ABSTRACT_MIN = 30  # below this, an existing summary is feed junk, not a real abstract

DOI_URL_PATTERNS = [
    re.compile(r"tandfonline\.com/doi/(?:full|abs)/([\w.\-/]+?)(?:\?|$)"),
    re.compile(r"doi\.org/([\w.\-/]+?)(?:\?|$)"),
    re.compile(r"link\.springer\.com/article/([\w.\-/]+?)(?:\?|$)"),
    re.compile(r"dx\.doi\.org/([\w.\-/]+?)(?:\?|$)"),
]


def extract_doi_from_text(*texts: str) -> str:
    for text in texts:
        if not text:
            continue
        m = DOI_RE.search(text)
        if m:
            return m.group(0).rstrip(".,;)")
    return ""


def _extract_doi_from_url(link: str) -> str | None:
    if not link:
        return None
    for pat in DOI_URL_PATTERNS:
        m = pat.search(link)
        if m:
            return m.group(1)
    return None


def _reconstruct_abstract(inverted_index) -> str | None:
    if not inverted_index:
        return None
    positions = {}
    for word, idxs in inverted_index.items():
        for i in idxs:
            positions[i] = word
    if not positions:
        return None
    return " ".join(positions[i] for i in sorted(positions))


def _openalex_get(url: str) -> dict:
    contact = config.OPENALEX_CONTACT_EMAIL or "research@example.invalid"
    if config.OPENALEX_API_KEY:
        url += ("&" if "?" in url else "?") + "api_key=" + urllib.parse.quote(config.OPENALEX_API_KEY)
    req = urllib.request.Request(url, headers={"User-Agent": f"rss-paper-triage (mailto:{contact})"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _normalize_title(t: str) -> str:
    return re.sub(r"[^a-z0-9 ]", "", (t or "").lower()).strip()


def _lookup_abstract_by_doi_or_title(title: str, link: str) -> str | None:
    contact = config.OPENALEX_CONTACT_EMAIL or "research@example.invalid"
    doi = _extract_doi_from_url(link)
    if doi:
        try:
            data = _openalex_get(f"https://api.openalex.org/works/doi:{urllib.parse.quote(doi)}?mailto={contact}")
            abstract = _reconstruct_abstract(data.get("abstract_inverted_index"))
            if abstract:
                return abstract
        except urllib.error.HTTPError as e:
            if e.code == 429:
                raise RateLimited()
            if e.code != 404:
                print(f"  DOI lookup error ({e.code}) for {doi}", file=sys.stderr)
        except Exception as e:
            print(f"  DOI lookup failed: {e}", file=sys.stderr)

    # Fallback: title search (covers e.g. ScienceDirect PII links with no DOI in the URL)
    try:
        q = urllib.parse.quote(title)
        data = _openalex_get(f"https://api.openalex.org/works?search={q}&per_page=1&mailto={contact}")
        results = data.get("results") or []
        if not results:
            return None
        candidate = results[0]
        if _normalize_title(candidate.get("title")) != _normalize_title(title):
            return None  # not confident it's the same paper
        return _reconstruct_abstract(candidate.get("abstract_inverted_index"))
    except urllib.error.HTTPError as e:
        if e.code == 429:
            raise RateLimited()
        print(f"  Title search failed: {e}", file=sys.stderr)
    except Exception as e:
        print(f"  Title search failed: {e}", file=sys.stderr)
        return None


def run_enrich(args: argparse.Namespace) -> int:
    db_path = args.db or config.DB_PATH
    conn = sqlite3.connect(db_path)
    ensure_columns(conn)

    # A non-empty `doi` means this row was already attempted (whether or not
    # OpenAlex had data for it) — re-running only touches untouched rows.
    rows = conn.execute(
        "SELECT id, link, entry_id, summary FROM entries WHERE doi IS NULL OR doi = ''"
    ).fetchall()
    total = len(rows)
    print(f"{total} rows not yet attempted — extracting DOIs and querying OpenAlex...")

    no_doi = enriched = no_data = 0
    for i, (row_id, link, entry_id, summary) in enumerate(rows, 1):
        doi = extract_doi_from_text(link, entry_id)
        if not doi:
            no_doi += 1
            continue

        result = fetch_openalex(doi)
        if result is None:   # rate limit / network: leave the row for a later run
            print("  OpenAlex lookup failed (rate limit or network); stopping here, re-run later.")
            break
        if result["topics"] or result["keywords"]:
            enriched += 1
        else:
            no_data += 1

        abstract_update = (
            result["abstract"] if result["abstract"] and (not summary or len(summary) < 200) else None
        )
        if abstract_update:
            conn.execute(
                "UPDATE entries SET doi=?, topics=?, keywords=?, abstract=? WHERE id=?",
                (doi, result["topics"], result["keywords"], abstract_update, row_id),
            )
        else:
            conn.execute(
                "UPDATE entries SET doi=?, topics=?, keywords=? WHERE id=?",
                (doi, result["topics"], result["keywords"], row_id),
            )

        if i % 100 == 0:
            conn.commit()
            print(f"  ...{i}/{total} ({enriched} enriched, {no_doi} no DOI, {no_data} DOI but no OpenAlex data)")

    conn.commit()
    conn.close()
    print(
        f"\nDone. {enriched} rows enriched, {no_doi} had no extractable DOI, "
        f"{no_data} had a DOI but OpenAlex returned no topic/keyword/abstract data."
    )
    return 0


class RateLimited(Exception):
    pass


MAX_ATTEMPTS = 4   # a paper OpenAlex can't find is retried on later runs, then given up


def run_abstracts(args: argparse.Namespace) -> int:
    from datetime import datetime, timedelta, timezone
    db_path = args.db or config.DB_PATH
    con = sqlite3.connect(db_path)
    cur = con.cursor()
    cur.execute("CREATE TABLE IF NOT EXISTS abstract_attempts (id INTEGER PRIMARY KEY, attempts INTEGER, last TEXT)")
    where = ""
    params: tuple = ()
    if getattr(args, "days", None):
        where = "WHERE e.fetched_at >= ?"
        params = ((datetime.now(timezone.utc) - timedelta(days=args.days)).isoformat(),)
    cur.execute(f"""SELECT e.id, e.journal, e.title, e.link, e.summary, e.abstract, COALESCE(a.attempts, 0)
                    FROM entries e LEFT JOIN abstract_attempts a ON a.id = e.id {where}
                    ORDER BY e.fetched_at DESC""", params)
    rows = cur.fetchall()
    from .paper_fetch import real_abstract
    needs_backfill = [r for r in rows if not real_abstract(r[4], r[5]) and r[6] < MAX_ATTEMPTS and r[2]]
    print(f"{len(rows)} entries checked, {len(needs_backfill)} still need an abstract (newest first)")

    if args.limit:
        needs_backfill = needs_backfill[: args.limit]
        print(f"Limiting to {len(needs_backfill)} for this run")

    found, not_found = 0, 0
    now = datetime.now(timezone.utc).isoformat()
    for i, (row_id, journal, title, link, old_summary, old_abstract, attempts) in enumerate(needs_backfill):
        try:
            abstract = _lookup_abstract_by_doi_or_title(title, link)
        except RateLimited:
            print("OpenAlex rate limit reached; stopping (not counted as misses). "
                  "Set OPENALEX_API_KEY in .env for a budget of your own.")
            break
        if abstract:
            found += 1
            print(f"[{i+1}/{len(needs_backfill)}] FOUND ({len(abstract)} chars): {title[:70]}")
            if not args.dry_run:
                cur.execute("UPDATE entries SET abstract = ? WHERE id = ?", (abstract, row_id))
        else:
            not_found += 1
            print(f"[{i+1}/{len(needs_backfill)}] miss: {title[:70]}")
            if not args.dry_run:
                cur.execute("INSERT OR REPLACE INTO abstract_attempts VALUES (?,?,?)", (row_id, attempts + 1, now))
        if not args.dry_run and i % 20 == 0:
            con.commit()
        time.sleep(args.delay)

    if not args.dry_run:
        con.commit()
    con.close()
    print(f"\nDone. Found abstracts for {found} ({not_found} misses).")
    return 0


def add_arguments(parser: argparse.ArgumentParser) -> None:
    # Nested subparsers ("backfill enrich" / "backfill abstracts") deliberately
    # use a different dest (_mode_run) than the top-level CLI's own `_run`
    # dispatch attribute (see cli.py) -- reusing `_run` here would collide:
    # argparse's default-filling only sets a dest if the namespace doesn't
    # already have it, so the outer "backfill" command's `_run=backfill.run`
    # default would win over these and `backfill.run` would call itself.
    sub = parser.add_subparsers(dest="mode", required=True)

    enrich_p = sub.add_parser("enrich", help="backfill topics/keywords/abstract via stored link/entry_id DOI extraction")
    enrich_p.set_defaults(_mode_run=run_enrich)

    abstracts_p = sub.add_parser("abstracts", help="abstract-only backfill via DOI or title search")
    abstracts_p.add_argument("--limit", type=int, default=None, help="only process this many entries (for testing)")
    abstracts_p.add_argument("--dry-run", action="store_true", help="don't write to the db")
    abstracts_p.add_argument("--delay", type=float, default=0.15, help="seconds between OpenAlex requests")
    abstracts_p.add_argument("--days", type=int, default=None, help="only papers fetched in the last N days")
    abstracts_p.set_defaults(_mode_run=run_abstracts)

    for p in (enrich_p, abstracts_p):
        p.add_argument("--db", dest="db", default=None, help="override the default feed_entries.db path")


def run(args: argparse.Namespace) -> int:
    return args._mode_run(args)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    add_arguments(parser)
    return run(parser.parse_args())


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""Stage 4 — Sonnet score: the real ranking signal, 0.00-2.00 plus field tags.

Input: every paper that passed the Haiku screen and has no score yet
(read from feed_entries.db). One isolated `claude -p --model sonnet` call per
paper, on the best text available (open full text when the publisher allows
it, otherwise the abstract), judged against your interest fields and
preferences. Returns a continuous score (0 = not relevant, 1 = worth a look,
2 = must-read), a one-sentence reason, and which interest fields it fits.

Stored in feed_entries.db (stage 'score'); a re-run only scores what is
missing. Output: data/reports/prioritized.json (papers scored in the last
lookback window, best first), read by the Notion push and the audio brief.

Usage:
    rss-triage prioritize-sonnet
    rss-triage prioritize-sonnet --limit 20 --dry-run
    rss-triage prioritize-sonnet --model opus --dry-run    # compare models without storing
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys

from . import config, interests, llm, paper_fetch, store

MAX_PAPER_TEXT_CHARS = 15000
SYSTEM_PROMPT = (
    "You are a precise academic-literature relevance scorer. You get one reader's research "
    "interest fields and preferences, and one paper. Apply them exactly as written and respond "
    "with exactly the JSON object requested, nothing else."
)

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def build_prompt(profile: str, field_list: list[str], paper: dict, text: str, source: str) -> str:
    return (
        "Score how well this paper matches the reader below. Output ONLY a JSON object:\n"
        '{"score": <float 0.00-2.00>, "why": "<one sentence>", "fields": ["<field name>", ...]}\n'
        "No markdown fence.\n\n"
        "SCORE: 0 = not relevant, 1 = worth a look, 2 = must-read. Use decimals (1.35, 0.7, 1.9) to "
        "express degree; do not round to a whole number unless the paper sits exactly on a boundary. "
        "Respect each field's Exclude line: a paper that only shares vocabulary scores low.\n"
        f"FIELDS: the names (exact spelling) of the interest fields it fits, from: {json.dumps(field_list)}. "
        "Empty list if none.\n"
        "WHY: name the specific finding or design that drives the score.\n\n"
        f"{profile}\n\n"
        f"PAPER:\nTitle: {paper.get('title', '')}\nJournal: {paper.get('journal', '')}\n"
        f"Authors: {paper.get('authors', '')}\nLink: {paper.get('link', '')}\n\n"
        f"TEXT (source: {source}):\n{text[:MAX_PAPER_TEXT_CHARS]}\n"
    )


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--model", default=None, help="claude --model (default: settings pipeline.score_model = sonnet)")
    parser.add_argument("--limit", type=int, default=None, help="max papers this run")
    parser.add_argument("--workers", type=int, default=3, help="parallel claude calls (default 3)")
    parser.add_argument("--dry-run", action="store_true", help="print scores, store nothing")
    parser.add_argument("--out", dest="out_path", default="prioritized.json")


def write_prioritized(conn, out_name="prioritized.json"):
    days = config.settings()["brief"]["lookback_days"]
    rows = store.paper_rows(conn, "c.score IS NOT NULL AND c.judged_at >= ?", (store.days_ago_iso(max(days, 7)),))
    rows.sort(key=lambda r: -(r["score"] or 0))
    (config.REPORTS_DIR / out_name).write_text(json.dumps(rows, indent=2, ensure_ascii=False), encoding="utf-8")
    return rows


def run(args: argparse.Namespace) -> int:
    config.ensure_data_dirs()
    model = args.model or config.settings()["pipeline"]["score_model"]
    if not llm.claude_available():
        print("The `claude` CLI is not on PATH. Install Claude Code and run `claude` once to log in.")
        return 1
    conn = store.connect()
    todo = store.paper_rows(conn, "s.relevant = 1 AND c.score IS NULL")
    if args.limit:
        todo = todo[: args.limit]
    print(f"Scoring {len(todo)} screened papers with {model}.")
    scored, failed = score_papers(conn, todo, model, args.workers, args.dry_run)
    rows = write_prioritized(conn, args.out_path)
    conn.close()
    print(f"\n{scored} scored, {failed} failed this run. {len(rows)} recent scored papers -> {args.out_path}")
    return 0


def score_papers(conn, todo: list[dict], model: str, workers: int = 3, dry_run: bool = False) -> tuple[int, int]:
    """Sonnet-scores `todo` (rows from store.paper_rows) and records each result
    (stage 'score', replacing an older score). Returns (scored, failed).
    Stops cleanly on a usage limit or Ctrl-C; what was scored is kept."""
    profile = config.reader_profile_text()
    names = interests.field_names()

    def call(paper):
        # each thread uses its own connection for the text cache
        c = sqlite3.connect(config.DB_PATH)
        try:
            text, source = paper_fetch.get_or_fetch_text(c, paper["journal"], paper["entry_id"],
                                                          paper["link"], paper["abstract"])
        finally:
            c.close()
        if not text:   # no abstract anywhere and paywalled: judge the title, and say so
            text, source = f"{paper['title']} (only the title is available)", "title_only"
        final = llm.run_claude(build_prompt(profile, names, paper, text, source), model, SYSTEM_PROMPT)
        return final, llm.extract_json_object((final or {}).get("result"))

    scored = failed = 0
    try:
        for i, (paper, (final, parsed)) in enumerate(llm.run_parallel(todo, call, workers), 1):
            try:
                score = max(0.0, min(2.0, float(parsed["score"])))
            except (TypeError, ValueError, KeyError):
                failed += 1
                print(f"[{i}/{len(todo)}] FAILED  {paper['title'][:80]}")
                continue
            why = (parsed.get("why") or "").strip()
            tags = interests.clean_tags(parsed.get("fields"), names)
            scored += 1
            print(f"[{i}/{len(todo)}] {score:.2f}  {paper['title'][:60]}  [{', '.join(tags)}]  -- {why}")
            if not dry_run:
                store.record(conn, paper["journal"], paper["entry_id"], "score", model=model, score=score,
                             why=why, fields=tags, tokens=llm.total_tokens((final or {}).get("usage")))
    except llm.UsageLimitHit as e:
        print(f"\nHit Claude's usage limit: {e.raw_message}. Scores so far are saved; re-run later to continue.")
    except KeyboardInterrupt:
        print("\nInterrupted. Scores so far are saved.")
    return scored, failed


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    add_arguments(parser)
    return run(parser.parse_args())


if __name__ == "__main__":
    raise SystemExit(main())

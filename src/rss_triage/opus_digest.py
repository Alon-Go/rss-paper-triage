#!/usr/bin/env python3
"""Stage 5 — Opus digest writer: the pipeline's actual deliverable.

Takes the top N (default 20) from Stage 4's prioritized.json and makes ONE
`claude -p` call that writes a synthesized markdown digest -- not a re-sorted
link list (Stages 2-4 already produce those as intermediate artifacts). The
digest groups papers by theme, gives each a short plain-language summary tied
to *why* it matches config/preferences.md (not generic praise), and calls out
cross-paper connections when the batch genuinely has them.

One call for the whole batch, not N calls -- the synthesis (seeing all N
papers together) is the point; N separate summaries would just be Stage 4's
rationales restated at higher cost. Per-paper text is capped
(--max-chars-per-paper) so a batch of 20 full-text papers doesn't blow past
context/cost limits silently.

This is the most expensive, least-parallelizable, least-retryable step in the
pipeline -- a failure partway (timeout, usage limit) means re-running the
whole digest from scratch, unlike Stages 3/4 which checkpoint per-item.
Acceptable given N is small and this runs infrequently (e.g. weekly); revisit
if usage-limit interruptions turn out to hit this stage often in practice.

Usage:
    rss-triage digest-opus
    rss-triage digest-opus --n 10 --model sonnet   # cheaper trial run
"""
from __future__ import annotations

import argparse
import json
import sqlite3
from datetime import datetime

from . import config, llm, paper_fetch

DEFAULT_N = 20
DEFAULT_MAX_CHARS_PER_PAPER = 3000
SYSTEM_PROMPT = (
    "You are writing a themed reading digest for one specific reader, from a "
    "batch of papers a cheaper filtering pipeline has already shortlisted as "
    "relevant to their stated preferences. Write real prose, not a bulleted "
    "restatement of metadata. Output markdown only -- no commentary about "
    "what you're about to do, no closing summary paragraph restating the "
    "digest's own contents."
)


def build_prompt(preferences_text: str, papers: list[dict], max_chars_per_paper: int) -> str:
    paper_blocks = []
    for i, p in enumerate(papers, 1):
        text = (p.get("_text") or "")[:max_chars_per_paper]
        paper_blocks.append(
            f"### Paper {i}\n"
            f"Title: {p.get('title', '')}\n"
            f"Journal: {p.get('journal', '')}\n"
            f"Authors: {p.get('authors', '')}\n"
            f"Link: {p.get('link', '')}\n"
            f"Stage 4 prioritizer score: {p.get('sonnet_score', 'n/a')} -- {p.get('sonnet_why', '')}\n"
            f"Text (source: {p.get('_source_label', 'unknown')}):\n{text}\n"
        )
    return (
        "Write a markdown reading digest covering ALL of the papers below, for "
        "the reader whose preferences follow. Structure:\n"
        "1. Group papers into 2-5 themes based on what they're actually about "
        "(not journal or method) -- use the theme as a markdown ## heading.\n"
        "2. Under each theme, give every paper a short paragraph: what it "
        "found, and specifically why it matches the reader's stated "
        "preferences (reference the actual preference, don't just say "
        "'relevant'). Link the paper's title to its Link.\n"
        "3. If two or more papers in the batch genuinely connect (same "
        "finding from different methods, a direct disagreement, one building "
        "on another), call that out explicitly -- don't force a connection "
        "that isn't there.\n"
        "4. No padding: no generic praise, no restating the reader's "
        "preferences back at them, no closing summary section.\n\n"
        "READER'S PREFERENCES:\n" + preferences_text + "\n\n"
        + "\n".join(paper_blocks)
    )


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--model", type=str, default="opus", help="claude -p --model value (default: opus)")
    parser.add_argument("--n", type=int, default=DEFAULT_N, help=f"how many top-scored papers to include (default {DEFAULT_N})")
    parser.add_argument("--max-chars-per-paper", type=int, default=DEFAULT_MAX_CHARS_PER_PAPER)
    parser.add_argument("--in", dest="in_path", default="prioritized.json")
    parser.add_argument("--dry-run", action="store_true", help="build and print the prompt size, but don't call the model")


def run(args: argparse.Namespace) -> int:
    config.ensure_data_dirs()
    in_path = config.REPORTS_DIR / args.in_path

    if not in_path.exists():
        print(f"No {in_path} -- run `rss-triage prioritize-sonnet` first.")
        return 1
    preferences_path = config.require_preferences()
    preferences_text = preferences_path.read_text(encoding="utf-8")

    scored = json.loads(in_path.read_text(encoding="utf-8"))
    top = sorted(scored, key=lambda r: -r.get("sonnet_score", 0))[: args.n]
    if not top:
        print("Nothing to digest -- prioritized.json is empty.")
        return 0
    print(f"Building a digest for the top {len(top)} of {len(scored)} scored papers.")

    conn = sqlite3.connect(config.DB_PATH)
    abstract_by_key = {
        (j, e): (a or s or "") for j, e, a, s in
        conn.execute("SELECT journal, entry_id, abstract, summary FROM entries")
    }
    for p in top:
        key = (p["journal"], p["entry_id"])
        abstract = abstract_by_key.get(key, "")
        text, source_label = paper_fetch.get_or_fetch_text(conn, key[0], key[1], p["link"], abstract)
        p["_text"] = text
        p["_source_label"] = source_label
    conn.close()

    prompt = build_prompt(preferences_text, top, args.max_chars_per_paper)
    print(f"Prompt built: {len(prompt)} chars across {len(top)} papers.")

    if args.dry_run:
        print("[dry-run] not calling the model.")
        return 0

    try:
        final = llm.run_claude(prompt, args.model, SYSTEM_PROMPT, timeout_s=300)
    except llm.UsageLimitHit as e:
        resume_note = f", resuming {e.reset_text}" if e.reset_text else " (resume time not stated -- try again later)"
        print(f"\nHit Claude's usage limit: {e.raw_message}{resume_note}.")
        print("No partial digest is saved -- this stage is one call for the whole batch. Re-run once the limit resets.")
        return 1
    if final is None or not final.get("result"):
        print("FAILED to generate a digest (call failed or returned empty).")
        return 1

    digest_md = final["result"].strip()
    tokens = llm.total_tokens(final.get("usage"))
    header = f"# Reading digest — {datetime.now().strftime('%Y-%m-%d')}\n\n"
    out_path = config.DIGESTS_DIR / f"{datetime.now().strftime('%Y-%m-%d')}.md"
    out_path.write_text(header + digest_md + "\n", encoding="utf-8")
    tokens_note = f" ({tokens} tokens)" if tokens is not None else ""
    print(f"\nWrote {out_path}{tokens_note}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    add_arguments(parser)
    return run(parser.parse_args())


if __name__ == "__main__":
    raise SystemExit(main())

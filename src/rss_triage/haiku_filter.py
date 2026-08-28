#!/usr/bin/env python3
"""Stage 3 — Haiku filter: cheap, coarse LLM pass over Stage 2's surfaced set.

Stage 2's local classifier is deliberately loose (recall-optimized, so it
still contains real noise). This stage's only job is cutting that volume
further before Stage 4 spends its heavier per-item cost: one isolated
`claude -p` call per candidate, asking a coarse binary judgment (relevant /
not, plus a one-line reason) against config/preferences.md. Cheap enough to
run on every surfaced item without a budget conversation.

Model defaults to Haiku but is swappable (--model) -- keeping that swap easy
is what let the pipeline this project grew out of validate that a cheaper
model's judgments correlate well enough with a pricier one's before trusting
it in the funnel (run the same batch through two models and compare).

Progress is saved after every item and on interruption (usage limit hit,
Ctrl-C) -- a partial run never loses what it already scored.

Usage:
    rss-triage filter-haiku
    rss-triage filter-haiku --model sonnet     # e.g. to compare against Stage 4's default model
    rss-triage filter-haiku --limit 20 --dry-run
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys

from . import config, llm, paper_fetch

MAX_PAPER_TEXT_CHARS = 8000  # coarse filter doesn't need the whole paper
SYSTEM_PROMPT = (
    "You are a fast, coarse relevance filter for academic papers. You will be "
    "given one reader's preference criteria and one paper's text. Decide only "
    "whether the paper is worth a closer, more careful look -- not a precise "
    "score. Respond with exactly the JSON object requested, nothing else."
)


def build_prompt(preferences_text: str, metadata: dict, paper_text: str, source_label: str) -> str:
    text = paper_text[:MAX_PAPER_TEXT_CHARS]
    return (
        "You are doing a fast first pass to cut a reading list down before a "
        "more careful review. Output ONLY a single JSON object: "
        '{"relevant": true|false, "why": "<one sentence>"}. No markdown fence, '
        "no other commentary. Err toward true when genuinely unsure -- a "
        "false positive here just costs one more careful review; a false "
        "negative silently drops a paper the reader would have wanted to see.\n\n"
        "READER'S PREFERENCES:\n" + preferences_text + "\n\n"
        f"PAPER METADATA:\nTitle: {metadata.get('title', '')}\n"
        f"Journal: {metadata.get('journal', '')}\n"
        f"Authors: {metadata.get('authors', '')}\n"
        f"Link: {metadata.get('link', '')}\n\n"
        f"PAPER TEXT (source: {source_label}):\n{text}\n"
    )


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--model", type=str, default="haiku", help="claude -p --model value (default: haiku)")
    parser.add_argument("--limit", type=int, default=None, help="max candidates to process this run")
    parser.add_argument("--dry-run", action="store_true", help="print verdicts but don't write the output report")
    parser.add_argument("--in", dest="in_path", default="surfaced.json")
    parser.add_argument("--out", dest="out_path", default="haiku_filtered.json")


def run(args: argparse.Namespace) -> int:
    config.ensure_data_dirs()
    in_path = config.REPORTS_DIR / args.in_path
    out_path = config.REPORTS_DIR / args.out_path

    if not in_path.exists():
        print(f"No {in_path} -- run `rss-triage train` first.")
        return 1
    preferences_path = config.require_preferences()
    preferences_text = preferences_path.read_text(encoding="utf-8")

    candidates = json.loads(in_path.read_text(encoding="utf-8"))
    if args.limit:
        candidates = candidates[: args.limit]

    conn = sqlite3.connect(config.DB_PATH)
    abstract_by_key = {
        (j, e): (a or s or "") for j, e, a, s in
        conn.execute("SELECT journal, entry_id, abstract, summary FROM entries")
    }

    results = []
    usage_limit_hit = None
    try:
        for i, cand in enumerate(candidates, 1):
            key = (cand["journal"], cand["entry_id"])
            print(f"[{i}/{len(candidates)}] {cand['title'][:80]}")
            abstract = abstract_by_key.get(key, "")
            text, source_label = paper_fetch.get_or_fetch_text(conn, key[0], key[1], cand["link"], abstract)
            if not text:
                print("  no text available -- skipping")
                continue

            prompt = build_prompt(preferences_text, cand, text, source_label)
            try:
                final = llm.run_claude(prompt, args.model, SYSTEM_PROMPT)
            except llm.UsageLimitHit as e:
                usage_limit_hit = e
                break
            if final is None:
                print("  FAILED to get a verdict")
                continue
            verdict = llm.extract_json_object(final.get("result"))
            if not verdict or "relevant" not in verdict:
                print("  FAILED to parse verdict")
                continue

            relevant = bool(verdict["relevant"])
            why = (verdict.get("why") or "").strip()
            print(f"  {'PASS' if relevant else 'cut'} -- {why or '(no reason given)'}")
            if relevant:
                results.append({**cand, "haiku_relevant": True, "haiku_why": why})
    except KeyboardInterrupt:
        print("\nInterrupted -- saving progress so far.")

    if usage_limit_hit:
        resume_note = (
            f", resuming {usage_limit_hit.reset_text}" if usage_limit_hit.reset_text
            else " (resume time not stated -- try again later)"
        )
        print(f"\nHit Claude's usage limit: {usage_limit_hit.raw_message}{resume_note}.")
        print("Stopping here -- everything scored so far is saved. Re-run this stage later; "
              "there's no resume logic yet (unlike Stage 4), so a re-run reprocesses the "
              "candidates already in surfaced.json from the start.")

    conn.close()

    if args.dry_run:
        print(f"\n[dry-run] would write {len(results)} candidates to {out_path}")
    else:
        out_path.write_text(json.dumps(results, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"\nWrote {len(results)} of {len(candidates)} candidates to {out_path}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    add_arguments(parser)
    return run(parser.parse_args())


if __name__ == "__main__":
    raise SystemExit(main())

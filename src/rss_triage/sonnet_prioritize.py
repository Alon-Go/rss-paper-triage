#!/usr/bin/env python3
"""Stage 4 — Sonnet prioritizer: the real ranking signal.

Runs on Stage 3's output. One isolated `claude -p` call per candidate, same
config/preferences.md, same cached paper text (full-text fetch attempted
first, abstract fallback, reused from Stage 3 if already cached), scoring
0.00-2.00 as a continuous scale (not three buckets) with a one-sentence
rationale.

Model defaults to Sonnet but is swappable (--model) and every run's per-item
token usage is reported, specifically so you can run the same batch through
two models (e.g. `--model haiku --out prioritized_haiku.json` then `--model
sonnet --out prioritized_sonnet.json`) and compare scores directly -- this is
how you'd validate Stage 3's cheaper model is actually trustworthy before
relying on it, rather than assuming it.

Progress is saved after every item and on interruption (usage limit hit,
Ctrl-C). A given candidate is only re-scored on a re-run if it's missing from
the output file that already exists at --out, so re-running after a usage
limit resumes for free.

Usage:
    rss-triage prioritize-sonnet
    rss-triage prioritize-sonnet --limit 20 --dry-run
    rss-triage prioritize-sonnet --model haiku --out haiku_scores.json   # for model comparison
"""
from __future__ import annotations

import argparse
import json
import sqlite3

from . import config, llm, paper_fetch

MAX_PAPER_TEXT_CHARS = 15000
SYSTEM_PROMPT = (
    "You are a precise academic-literature relevance scorer. You will be given "
    "one reader's preference criteria and one paper's text. Apply the criteria "
    "exactly as written and respond with exactly the JSON object requested -- "
    "nothing else."
)


def build_prompt(preferences_text: str, metadata: dict, paper_text: str, source_label: str) -> str:
    text = paper_text[:MAX_PAPER_TEXT_CHARS]
    return (
        "You are helping rank academic papers by how well they match one specific "
        "reader's research interests, described below. Read the paper text and "
        "output ONLY a single JSON object: {\"score\": <float>, \"why\": \"<one "
        "sentence>\"}. No markdown fence, no other commentary.\n\n"
        "SCORE FORMAT: a float between 0.00 and 2.00, on this scale: 0 = not "
        "relevant, 1 = moderately relevant, 2 = must-read. Use decimals to express "
        "degree and confidence -- e.g. 1.35, 0.7, 1.9 are all valid and usually "
        "MORE appropriate than a round number. Do not round to a whole number "
        "unless the paper genuinely sits exactly on a category boundary.\n\n"
        "READER'S PREFERENCES:\n" + preferences_text + "\n\n"
        f"PAPER METADATA:\nTitle: {metadata.get('title', '')}\n"
        f"Journal: {metadata.get('journal', '')}\n"
        f"Authors: {metadata.get('authors', '')}\n"
        f"Link: {metadata.get('link', '')}\n\n"
        f"PAPER TEXT (source: {source_label}):\n{text}\n"
    )


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--model", type=str, default="sonnet", help="claude -p --model value (default: sonnet)")
    parser.add_argument("--limit", type=int, default=None, help="max candidates to process this run")
    parser.add_argument("--dry-run", action="store_true", help="score but don't write the output report")
    parser.add_argument("--in", dest="in_path", default="haiku_filtered.json")
    parser.add_argument("--out", dest="out_path", default="prioritized.json")


def run(args: argparse.Namespace) -> int:
    config.ensure_data_dirs()
    in_path = config.REPORTS_DIR / args.in_path
    out_path = config.REPORTS_DIR / args.out_path

    if not in_path.exists():
        print(f"No {in_path} -- run `rss-triage filter-haiku` first (or point --in at another report).")
        return 1
    preferences_path = config.require_preferences()
    preferences_text = preferences_path.read_text(encoding="utf-8")

    candidates = json.loads(in_path.read_text(encoding="utf-8"))
    already_scored = {}
    if out_path.exists():
        for rec in json.loads(out_path.read_text(encoding="utf-8")):
            already_scored[(rec["journal"], rec["entry_id"])] = rec
    todo = [c for c in candidates if (c["journal"], c["entry_id"]) not in already_scored]
    if args.limit:
        todo = todo[: args.limit]
    print(f"{len(candidates)} candidates, {len(already_scored)} already scored, {len(todo)} to do this run.")

    conn = sqlite3.connect(config.DB_PATH)
    abstract_by_key = {
        (j, e): (a or s or "") for j, e, a, s in
        conn.execute("SELECT journal, entry_id, abstract, summary FROM entries")
    }

    results = dict(already_scored)
    usage_limit_hit = None
    try:
        for i, cand in enumerate(todo, 1):
            key = (cand["journal"], cand["entry_id"])
            print(f"[{i}/{len(todo)}] {cand['title'][:80]}")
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
                print("  FAILED to score")
                continue
            parsed = llm.extract_json_object(final.get("result"))
            if not parsed or "score" not in parsed:
                print("  FAILED to parse score")
                continue
            try:
                score = max(0.0, min(2.0, float(parsed["score"])))
            except (TypeError, ValueError):
                print("  FAILED to parse score")
                continue
            why = (parsed.get("why") or "").strip()
            tokens = llm.total_tokens(final.get("usage"))
            tokens_note = f", {tokens} tokens" if tokens is not None else ""
            print(f"  {score:.2f}{tokens_note} -- {why or '(no rationale returned)'}")
            results[key] = {**cand, "sonnet_score": score, "sonnet_why": why, "sonnet_model": args.model, "sonnet_tokens": tokens}
    except KeyboardInterrupt:
        print("\nInterrupted -- saving progress so far.")

    if usage_limit_hit:
        resume_note = (
            f", resuming {usage_limit_hit.reset_text}" if usage_limit_hit.reset_text
            else " (resume time not stated -- try again later)"
        )
        print(f"\nHit Claude's usage limit: {usage_limit_hit.raw_message}{resume_note}.")
        print("Stopping here -- everything scored so far is saved. Re-run this stage once the "
              "limit resets; already-scored candidates are skipped automatically.")

    conn.close()

    out_list = sorted(results.values(), key=lambda r: -r.get("sonnet_score", 0))
    if args.dry_run:
        print(f"\n[dry-run] would write {len(out_list)} scored candidates to {out_path}")
    else:
        out_path.write_text(json.dumps(out_list, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"\nWrote {len(out_list)} scored candidates to {out_path}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    add_arguments(parser)
    return run(parser.parse_args())


if __name__ == "__main__":
    raise SystemExit(main())

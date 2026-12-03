#!/usr/bin/env python3
"""Stage 3 — Haiku screen: cheap relevant / not-relevant call per paper.

Input: data/reports/surfaced.json (the local model's picks). One isolated
`claude -p --model haiku` call per paper (title + abstract only: screening
does not need the full text), judged against your interest fields and
preferences. Errs toward "relevant" when unsure: a false positive costs one
Sonnet call, a false negative loses the paper.

Every verdict is stored in feed_entries.db (table `judgments`, stage
'screen'), so a paper is never screened twice and an interrupted run resumes
where it stopped. Output: data/reports/haiku_filtered.json (papers that
passed and still await Sonnet).

Usage:
    rss-triage filter-haiku
    rss-triage filter-haiku --limit 20 --dry-run
    rss-triage filter-haiku --model sonnet       # compare a stronger screener
"""
from __future__ import annotations

import argparse
import json
import sys

from . import config, llm, store
from .paper_fetch import real_abstract

MAX_TEXT_CHARS = 3000
SYSTEM_PROMPT = (
    "You are a fast, coarse relevance screen for academic papers. You get one reader's "
    "research interest fields and one paper. Decide only whether the paper deserves a "
    "careful look. Respond with exactly the JSON object requested, nothing else."
)

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def build_prompt(profile: str, paper: dict) -> str:
    return (
        "Screen this paper for the reader below. Output ONLY a JSON object: "
        '{"relevant": true|false, "why": "<one short sentence>"}. No markdown fence.\n'
        "Relevant = it plausibly fits at least one interest field (respect each field's Exclude line). "
        "When genuinely unsure, answer true.\n\n"
        f"{profile}\n\n"
        f"PAPER:\nTitle: {paper.get('title', '')}\nJournal: {paper.get('journal', '')}\n"
        f"Abstract: {(paper.get('abstract') or '(none available; judge from the title)')[:MAX_TEXT_CHARS]}\n"
    )


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--model", default=None, help="claude --model (default: settings pipeline.screen_model = haiku)")
    parser.add_argument("--limit", type=int, default=None, help="max papers this run")
    parser.add_argument("--workers", type=int, default=3, help="parallel claude calls (default 3)")
    parser.add_argument("--dry-run", action="store_true", help="print verdicts, store nothing")
    parser.add_argument("--in", dest="in_path", default="surfaced.json")
    parser.add_argument("--out", dest="out_path", default="haiku_filtered.json")


def run(args: argparse.Namespace) -> int:
    config.ensure_data_dirs()
    model = args.model or config.settings()["pipeline"]["screen_model"]
    in_path = config.REPORTS_DIR / args.in_path
    if not in_path.exists():
        print(f"No {in_path.name}; run `rss-triage train` first.")
        return 1
    if not llm.claude_available():
        print("The `claude` CLI is not on PATH. Install Claude Code and run `claude` once to log in.")
        return 1
    profile = config.reader_profile_text()

    conn = store.connect()
    done = store.judged_keys(conn, "screen")
    abstracts = {(j, e): real_abstract(a, s) for j, e, a, s in conn.execute(
        "SELECT journal, entry_id, abstract, summary FROM entries")}
    todo = [c for c in json.loads(in_path.read_text(encoding="utf-8")) if (c["journal"], c["entry_id"]) not in done]
    if args.limit:
        todo = todo[: args.limit]
    print(f"Screening {len(todo)} papers with {model} ({len(done)} screened before).")

    def call(cand):
        paper = {**cand, "abstract": abstracts.get((cand["journal"], cand["entry_id"]), "")}
        final = llm.run_claude(build_prompt(profile, paper), model, SYSTEM_PROMPT)
        return final, llm.extract_json_object((final or {}).get("result"))

    passed = failed = 0
    try:
        for i, (cand, (final, verdict)) in enumerate(llm.run_parallel(todo, call, args.workers), 1):
            if not verdict or "relevant" not in verdict:
                failed += 1
                print(f"[{i}/{len(todo)}] FAILED  {cand['title'][:80]}")
                continue
            relevant = bool(verdict["relevant"])
            why = (verdict.get("why") or "").strip()
            passed += relevant
            print(f"[{i}/{len(todo)}] {'PASS' if relevant else 'cut '}  {cand['title'][:70]}  -- {why}")
            if not args.dry_run:
                store.record(conn, cand["journal"], cand["entry_id"], "screen", model=model, relevant=relevant,
                             why=why, tokens=llm.total_tokens((final or {}).get("usage")))
    except llm.UsageLimitHit as e:
        print(f"\nHit Claude's usage limit: {e.raw_message}. Verdicts so far are saved; re-run later to continue.")
    except KeyboardInterrupt:
        print("\nInterrupted. Verdicts so far are saved.")

    pending = store.paper_rows(conn, "s.relevant = 1 AND c.score IS NULL")
    conn.close()
    (config.REPORTS_DIR / args.out_path).write_text(json.dumps(pending, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\n{passed} passed, {failed} failed this run. {len(pending)} papers await Sonnet -> {args.out_path}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    add_arguments(parser)
    return run(parser.parse_args())


if __name__ == "__main__":
    raise SystemExit(main())

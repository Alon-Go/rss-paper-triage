#!/usr/bin/env python3
"""rss-triage — turn a pile of journal RSS feeds into a weekly reading digest.

See PRD.md for the full pipeline design (six stages: init, scope, train,
filter-haiku, prioritize-sonnet, digest-opus). Run `rss-triage <command> -h`
for any command's own options.
"""
from __future__ import annotations

import argparse
import sys

from . import (
    backfill,
    compare_features,
    discover_feeds,
    export,
    fetch,
    feedback,
    haiku_filter,
    intake,
    local_filter,
    opus_digest,
    scope,
    sonnet_prioritize,
)


def _add_command(subparsers, name: str, module, help_text: str) -> None:
    p = subparsers.add_parser(name, help=help_text, description=module.__doc__,
                               formatter_class=argparse.RawDescriptionHelpFormatter)
    module.add_arguments(p)
    p.set_defaults(_run=module.run)


def run_full_pipeline(args: argparse.Namespace) -> int:
    """`rss-triage run` — chains fetch -> train -> filter-haiku ->
    prioritize-sonnet -> digest-opus, the automated part of the pipeline.
    Stages 0 (init) and 1 (scope) stay manual/interactive on purpose — they
    need a human in the loop, so they're never part of this chain."""
    steps = [
        ("fetch", fetch, argparse.Namespace(feeds_config=None, db=None, include_unverified=False,
                                             journal=None, digest=True, no_enrich=False)),
        ("train", local_filter, argparse.Namespace(target_recall=args.target_recall, uncertain=20)),
        ("filter-haiku", haiku_filter, argparse.Namespace(model="haiku", limit=None, dry_run=False,
                                                           in_path="surfaced.json", out_path="haiku_filtered.json")),
        ("prioritize-sonnet", sonnet_prioritize, argparse.Namespace(model="sonnet", limit=None, dry_run=False,
                                                                     in_path="haiku_filtered.json", out_path="prioritized.json")),
        ("digest-opus", opus_digest, argparse.Namespace(model="opus", n=args.digest_n, max_chars_per_paper=3000,
                                                         in_path="prioritized.json", dry_run=False)),
    ]
    for name, module, step_args in steps:
        print(f"\n===== {name} =====")
        rc = module.run(step_args)
        if rc:
            print(f"\n`{name}` failed (exit {rc}) -- stopping the chain.")
            return rc
    print("\n===== done =====")
    return 0


def add_run_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--target-recall", type=float, default=0.9, help="Stage 2's recall target")
    parser.add_argument("--digest-n", type=int, default=20, help="how many top-scored papers Stage 5 digests")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="rss-triage", description=__doc__,
                                      formatter_class=argparse.RawDescriptionHelpFormatter)
    subparsers = parser.add_subparsers(dest="command", required=True)

    _add_command(subparsers, "init", intake, "Stage 0 — set up feeds.json and preferences.md (run this first)")
    _add_command(subparsers, "fetch", fetch, "pull new entries from configured RSS/Atom feeds")
    _add_command(subparsers, "discover-feeds", discover_feeds, "verify/repair feed URLs in feeds.json")
    _add_command(subparsers, "backfill", backfill, "backfill enrichment/abstracts for older stored entries")
    _add_command(subparsers, "scope", scope, "Stage 1 — interactive labeling session")
    _add_command(subparsers, "train", local_filter, "Stage 2 — fit/score the local recall filter")
    _add_command(subparsers, "compare-features", compare_features, "dev tool: TF-IDF vs. embeddings on your own labels")
    _add_command(subparsers, "filter-haiku", haiku_filter, "Stage 3 — cheap coarse LLM filter")
    _add_command(subparsers, "prioritize-sonnet", sonnet_prioritize, "Stage 4 — float-score prioritizer")
    _add_command(subparsers, "digest-opus", opus_digest, "Stage 5 — write the synthesized reading digest")
    _add_command(subparsers, "export", export, "re-sort/reshape a report file for external use")
    _add_command(subparsers, "feedback", feedback, "fold corrections back into labels.jsonl")

    run_p = subparsers.add_parser("run", help="chain fetch -> train -> filter-haiku -> prioritize-sonnet -> digest-opus",
                                   description=run_full_pipeline.__doc__)
    add_run_arguments(run_p)
    run_p.set_defaults(_run=run_full_pipeline)

    try:
        from .integrations import notion
        notion_push_p = subparsers.add_parser(
            "notion-push", help="optional plugin: push a report's candidates into Notion",
            description=notion.run_push.__doc__,
        )
        notion.add_push_arguments(notion_push_p)
        notion_push_p.set_defaults(_run=notion.run_push)

        notion_pull_p = subparsers.add_parser(
            "notion-pull-feedback", help="optional plugin: export Notion's Revised Rank column for `feedback`",
            description=notion.run_pull_feedback.__doc__,
        )
        notion.add_pull_feedback_arguments(notion_pull_p)
        notion_pull_p.set_defaults(_run=notion.run_pull_feedback)
    except ImportError:
        pass

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args._run(args)


if __name__ == "__main__":
    sys.exit(main())

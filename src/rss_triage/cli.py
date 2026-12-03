#!/usr/bin/env python3
"""rss-triage — journal RSS feeds -> local filter -> Haiku screen -> Sonnet score
-> Notion ranking board -> morning audio brief (optionally on a private YouTube playlist
or a Spotify podcast feed).

Start here:   rss-triage init      then   rss-triage doctor
Every day:    rss-triage run
Help for one command:   rss-triage <command> -h
"""
from __future__ import annotations

import argparse
import sys

from . import (
    config,
    backfill,
    brief,
    compare_features,
    discover_feeds,
    doctor,
    export,
    feedback,
    fetch,
    haiku_filter,
    intake,
    interests,
    local_filter,
    opus_digest,
    scope,
    sonnet_prioritize,
    youtube,
    fields,
    podcast,
)
from .integrations import notion

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def _add(subparsers, name, add_args, run, help_text, doc=None):
    p = subparsers.add_parser(name, help=help_text, description=doc or help_text,
                              formatter_class=argparse.RawDescriptionHelpFormatter)
    add_args(p)
    p.set_defaults(_run=run)
    return p


def _module(subparsers, name, module, help_text):
    return _add(subparsers, name, module.add_arguments, module.run, help_text, module.__doc__)


def run_full_pipeline(args: argparse.Namespace) -> int:
    """`rss-triage run` — the daily chain. Optional stages (Notion, brief,
    YouTube) are skipped with a note when not configured. A failed stage
    stops the chain only when later stages depend on it."""
    ns = argparse.Namespace
    steps = [
        ("sync ratings", notion.run_sync, ns(), False),
        ("fetch", fetch.run, ns(feeds_config=None, db=None, include_unverified=False, journal=None,
                                digest=False, no_enrich=False), True),
        # many feeds (e.g. ScienceDirect) carry no abstract; fill them from OpenAlex before any judging
        ("complete abstracts", backfill.run, ns(_mode_run=backfill.run_abstracts, db=None, limit=150, dry_run=False,
                                                delay=0.15, days=config.settings()["pipeline"]["window_days"]), False),
        ("local model", local_filter.run, ns(target_recall=None, max_surfaced=None, uncertain=20, all_time=False), True),
        ("haiku screen", haiku_filter.run, ns(model=None, limit=args.limit, workers=args.workers, dry_run=False,
                                              in_path="surfaced.json", out_path="haiku_filtered.json"), True),
        ("sonnet score", sonnet_prioritize.run, ns(model=None, limit=args.limit, workers=args.workers, dry_run=False,
                                                   out_path="prioritized.json"), True),
        ("notion push", notion.run_push, ns(min_score=None, dry_run=False), False),
    ]
    if not args.no_brief:
        steps.append(("audio brief", brief.run, ns(n=None, min_score=None, field=None, script_only=False,
                                                   no_upload=args.no_upload, force=False), False))
    failures = []
    for name, fn, step_args, required in steps:
        print(f"\n===== {name} =====", flush=True)
        try:
            rc = fn(step_args)
        except SystemExit as e:   # config guards raise SystemExit with a message
            print(e)
            rc = 1
        if rc:
            failures.append(name)
            if required:
                print(f"\n`{name}` failed; stopping (later stages need it).")
                break
    print("\n===== done =====" + (f" (problems: {', '.join(failures)})" if failures else ""))
    return 1 if failures else 0


def add_run_arguments(p: argparse.ArgumentParser) -> None:
    p.add_argument("--limit", type=int, default=None, help="cap papers per LLM stage (testing)")
    p.add_argument("--workers", type=int, default=3, help="parallel claude calls")
    p.add_argument("--no-brief", action="store_true", help="skip the audio brief")
    p.add_argument("--no-upload", action="store_true", help="build the brief but don't upload (YouTube/Spotify)")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="rss-triage", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True, metavar="<command>")

    # setup
    _module(sub, "init", intake, "onboarding: feeds, interest fields, preferences")
    _module(sub, "interests", interests, "create/update interest fields (manual, CV, publications, ORCID)")
    _module(sub, "field", fields, "add one field + catch-up, follow a field separately, field status")
    _module(sub, "doctor", doctor, "check the install and print the next steps")
    _add(sub, "notion-setup", notion.add_setup_arguments, notion.run_setup,
         "create the Notion ranking board under a page you shared with your integration", notion.__doc__)
    _add(sub, "tts-setup", brief.add_tts_setup_arguments, brief.run_tts_setup, "download the Kokoro voice model (~340 MB)")
    _add(sub, "youtube-auth", youtube.add_auth_arguments, youtube.run_auth,
         "connect a YouTube channel and create the private playlist", youtube.__doc__)
    _add(sub, "youtube-check", youtube.add_check_arguments, youtube.run_check, "test the YouTube token")
    _add(sub, "podcast-setup", podcast.add_setup_arguments, podcast.run_setup,
         "Spotify: publish the briefs as a podcast feed (PUBLIC) instead of / besides YouTube", podcast.__doc__)
    _add(sub, "podcast-publish", podcast.add_publish_arguments, podcast.run_publish,
         "(re)publish every brief MP3 to the podcast feed")

    # daily
    _add(sub, "run", add_run_arguments, run_full_pipeline, "the daily chain (fetch -> ... -> brief)",
         run_full_pipeline.__doc__)
    _module(sub, "fetch", fetch, "pull new papers from your feeds")
    _module(sub, "train", local_filter, "local model: pick papers for the Haiku screen")
    _module(sub, "filter-haiku", haiku_filter, "Haiku screen: relevant / not relevant")
    _module(sub, "prioritize-sonnet", sonnet_prioritize, "Sonnet score 0-2 + field tags")
    _add(sub, "notion-push", notion.add_push_arguments, notion.run_push, "add scored papers to the Notion board")
    _add(sub, "sync-ratings", notion.add_sync_arguments, notion.run_sync, "pull your Notion ratings into training labels")
    _module(sub, "brief", brief, "build the morning audio brief (and upload it)")

    # ranking / feedback without Notion
    _module(sub, "scope", scope, "rate papers in the terminal (training labels)")
    _module(sub, "feedback", feedback, "fold a JSON file of ratings into labels")

    # maintenance / extras
    _module(sub, "discover-feeds", discover_feeds, "verify/repair feed URLs in feeds.json")
    _module(sub, "backfill", backfill, "backfill abstracts/enrichment for older papers")
    _module(sub, "digest-opus", opus_digest, "optional written digest of the top papers (one Opus call)")
    _module(sub, "export", export, "re-sort/reshape a report file")
    _module(sub, "compare-features", compare_features, "dev: TF-IDF vs embeddings on your labels")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args._run(args)


if __name__ == "__main__":
    sys.exit(main())

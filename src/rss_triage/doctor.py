#!/usr/bin/env python3
"""Check the install and say what to do next.

Each line is OK / -- (optional, off) / !! (needed). The "Next steps" list at
the end is ordered: do the first one first. Safe to run any time; it changes
nothing. `--json` prints the same as JSON (for Claude Code or scripts).

Usage:
    rss-triage doctor
    rss-triage doctor --json
    rss-triage doctor --online      # also test Notion and YouTube credentials (network)
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import shutil
import sqlite3
import subprocess
import sys

from . import config, interests


def _has(module: str) -> bool:
    return importlib.util.find_spec(module) is not None


def checks(online: bool = False) -> list[dict]:
    out = []

    def add(name, status, detail, fix=""):
        out.append({"check": name, "status": status, "detail": detail, "fix": fix})

    # core
    v = sys.version_info
    add("python", "ok" if v >= (3, 10) else "need", f"{v.major}.{v.minor}", "Install Python 3.10 or newer.")
    missing = [m for m in ("feedparser", "sklearn", "sentence_transformers", "requests", "trafilatura", "numpy")
               if not _has(m)]
    add("python packages", "need" if missing else "ok", ", ".join(missing) or "core installed",
        'pip install -e .   (inside the venv)')
    add("pypdf (CV / PDF reading)", "ok" if _has("pypdf") else "optional", "", "pip install pypdf")

    claude = shutil.which("claude")
    if claude:
        try:
            ver = subprocess.run([claude, "--version"], capture_output=True, text=True, timeout=20).stdout.strip()
        except (OSError, subprocess.TimeoutExpired):
            ver = "found"
        add("claude CLI (Haiku/Sonnet calls)", "ok", ver)
    else:
        add("claude CLI (Haiku/Sonnet calls)", "need", "not on PATH",
            "Install Claude Code (https://code.claude.com), then run `claude` once and log in.")

    # config
    add("feeds", "ok" if config.FEEDS_PATH.exists() else "need",
        f"{len(json.loads(config.FEEDS_PATH.read_text(encoding='utf-8')))} feeds" if config.FEEDS_PATH.exists() else "no config/feeds.json",
        "rss-triage init --feeds-only")
    names = interests.field_names()
    add("interest fields", "ok" if names else "need", ", ".join(names) or "no config/interests.md",
        "rss-triage interests --from-cv <cv.pdf>  |  --from-pubs <list>  |  --orcid <id>  |  --manual")
    add("scoring preferences", "ok" if config.PREFERENCES_PATH.exists() else "optional",
        "config/preferences.md" if config.PREFERENCES_PATH.exists() else "none (interests alone work)",
        "rss-triage init --preferences-only")

    # data
    n_papers = n_scored = 0
    if config.DB_PATH.exists():
        con = sqlite3.connect(config.DB_PATH)
        n_papers = con.execute("SELECT COUNT(*) FROM entries").fetchone()[0]
        try:
            n_scored = con.execute("SELECT COUNT(*) FROM judgments WHERE stage='score'").fetchone()[0]
        except sqlite3.OperationalError:
            pass
        con.close()
    add("papers fetched", "ok" if n_papers else "need", f"{n_papers} papers, {n_scored} Sonnet-scored", "rss-triage fetch")
    n_labels = sum(1 for _ in config.LABELS_PATH.open(encoding="utf-8")) if config.LABELS_PATH.exists() else 0
    min_labels = config.settings()["pipeline"]["min_labels_for_classifier"]
    add("labels (local model training)", "ok" if n_labels >= min_labels else "optional",
        f"{n_labels} labels ({'classifier mode' if n_labels >= min_labels else f'cold start until {min_labels}'})",
        "Rate papers on the Notion board, or run rss-triage scope")
    add("OpenAlex", "ok" if config.OPENALEX_CONTACT_EMAIL else "optional",
        ("key set" if config.OPENALEX_API_KEY else "no key (shared free budget)") if config.OPENALEX_CONTACT_EMAIL
        else "OPENALEX_CONTACT_EMAIL not set", "Add OPENALEX_CONTACT_EMAIL (and optionally OPENALEX_API_KEY) to .env")

    # notion
    from .integrations import notion
    why = notion.configured()
    status, detail = ("ok", "board configured") if not why else ("optional", why)
    if not why and online:
        try:
            notion.client().query(config.env("NOTION_DATA_SOURCE_ID"), {"property": "Name", "title": {"is_not_empty": True}})
            detail = "board reachable"
        except Exception as e:  # noqa: BLE001
            status, detail = "need", f"board not reachable: {str(e)[:150]}"
    add("Notion ranking board", status, detail,
        "Put NOTION_TOKEN in .env, share a page with the integration, then rss-triage notion-setup --parent <page URL>")

    # audio
    from . import brief
    missing_tts = brief.tts_ready()
    add("audio brief (TTS + ffmpeg)", "optional" if missing_tts else "ok", missing_tts or "ready",
        'pip install -e ".[audio]"  then  rss-triage tts-setup  (+ ffmpeg on PATH)')

    # youtube
    from . import youtube
    why = youtube.configured()
    status, detail = ("ok", "configured") if not why else ("optional", why)
    if not why and online:
        err = youtube.check()
        status, detail = ("ok", "token valid") if not err else ("need", err)
    add("YouTube playlist", status, detail, "rss-triage youtube-auth --client-secret <client_secret.json>  (see HOWTO.md)")

    # spotify (podcast feed)
    from . import podcast
    why = podcast.configured()
    add("Spotify podcast feed (public)", "ok" if not why else "optional",
        f"feed {podcast.feed_url()}" if not why else why,
        "rss-triage podcast-setup --github-repo <name> --owner-email <you@x>  (see HOWTO.md)")

    # fields followed separately
    sep = interests.separate_fields() if config.INTERESTS_PATH.exists() else []
    if sep:
        add("fields followed separately", "ok", ", ".join(sep), "")

    # git hygiene: secrets must stay out of the repo
    try:
        tracked = subprocess.run(["git", "ls-files"], cwd=config.REPO_ROOT, capture_output=True, text=True,
                                 timeout=20).stdout.split()
        leaks = [f for f in tracked if f == ".env" or f.startswith("data/") and not f.endswith(".gitkeep")
                 or f in ("config/interests.md", "config/settings.json", "config/feeds.json") or "client_secret" in f]
        add("secrets not tracked by git", "need" if leaks else "ok", ", ".join(leaks) or "clean",
            "git rm --cached <file>  (the file stays on disk; .gitignore keeps it out)")
    except (OSError, subprocess.TimeoutExpired):
        pass
    return out


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--online", action="store_true", help="also test Notion/YouTube credentials over the network")


def run(args: argparse.Namespace) -> int:
    results = checks(args.online)
    if args.json:
        print(json.dumps(results, indent=2))
        return 0
    marks = {"ok": "OK", "optional": "--", "need": "!!"}
    for r in results:
        print(f"[{marks[r['status']]}] {r['check']}: {r['detail']}")
    needed = [r for r in results if r["status"] == "need"]
    optional = [r for r in results if r["status"] == "optional" and r["fix"]]
    print("\nNext steps:")
    if not needed:
        print("  Core pipeline ready. Daily run: rss-triage run")
    for i, r in enumerate(needed, 1):
        print(f"  {i}. {r['check']}: {r['fix']}")
    if optional:
        print("\nOptional extras:")
        for r in optional:
            print(f"  - {r['check']}: {r['fix']}")
    return 1 if needed else 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    add_arguments(parser)
    return run(parser.parse_args())


if __name__ == "__main__":
    raise SystemExit(main())

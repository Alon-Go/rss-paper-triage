#!/usr/bin/env python3
"""Stage 0 — Onboarding: pick feeds, define your interest fields, set preferences.

Three things a fresh clone needs, none of which can be guessed for you:

1. Feeds (config/feeds.json): which journals / arXiv categories to watch.
2. Interest fields (config/interests.md): your research areas. Typed by hand,
   or extracted by Claude from your CV, a publication list, or your ORCID.
3. Scoring preferences (config/preferences.md, optional): what makes a paper
   a must-read vs. a near-miss for you. Sharpens Sonnet's scores.

Everything is a plain file you can edit later. Re-running never silently
overwrites: each step asks first.

Usage:
    rss-triage init                          # all steps, interactive
    rss-triage init --feeds-only
    rss-triage init --interests-only
    rss-triage init --preferences-only
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import config, interests

for _stream in (sys.stdout, sys.stdin):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8", errors="replace")


def _ask(prompt: str, default: str | None = None) -> str:
    suffix = f" [{default}]" if default is not None else ""
    raw = input(f"{prompt}{suffix} > ").strip()
    return raw or (default or "")


def _ask_yes_no(prompt: str, default_yes: bool = True) -> bool:
    hint = "Y/n" if default_yes else "y/N"
    raw = input(f"{prompt} [{hint}] > ").strip().lower()
    if not raw:
        return default_yes
    return raw.startswith("y")


def _ask_bullets(prompt: str) -> list[str]:
    print(f"{prompt}\n(one per line, blank line to finish)")
    bullets = []
    while True:
        line = input("  - ").strip()
        if not line:
            break
        bullets.append(line)
    return bullets


# ------------------------------------------------------------------ 1. feeds

def run_feed_intake(feeds_path=None) -> None:
    feeds_path = feeds_path or config.FEEDS_PATH
    if feeds_path.exists():
        if not _ask_yes_no(f"{feeds_path} already exists. Replace it?", default_yes=False):
            print("Keeping existing feeds.json.")
            return

    example = json.loads(config.FEEDS_EXAMPLE_PATH.read_text(encoding="utf-8"))
    names = list(example.keys())

    print(f"\n--- Step 1: feeds ---\n{len(names)} example feeds are bundled "
          "(psychology, HCI, cognitive science, decision science, arXiv).")
    for i, name in enumerate(names, 1):
        verified = "" if example[name].get("verified") else "  (unverified: publisher blocks bots)"
        print(f"  {i:>2}. {name}{verified}")

    print("\nPick which to include: comma-separated numbers or ranges (e.g. 1-5,9), "
          "'all', or 'none'. You can add your own feeds next, or edit config/feeds.json later.")
    choice = _ask("Selection", default="all")

    selected: dict = {}
    if choice.lower() == "all":
        selected = dict(example)
    elif choice.lower() != "none":
        for part in choice.split(","):
            part = part.strip()
            if not part:
                continue
            try:
                lo, _, hi = part.partition("-")
                for idx in range(int(lo), int(hi or lo) + 1):
                    if 1 <= idx <= len(names):
                        selected[names[idx - 1]] = example[names[idx - 1]]
                    else:
                        print(f"  skipping out-of-range: {idx}")
            except ValueError:
                print(f"  skipping unrecognized selection: {part}")

    print("\nAdd a custom RSS/Atom feed now? (leave name blank to stop)\n"
          "arXiv categories work too: https://rss.arxiv.org/rss/<category>, e.g. q-bio.NC")
    while True:
        name = _ask("Journal/site name (blank to finish)")
        if not name:
            break
        url = _ask(f"RSS/Atom URL for {name!r}")
        if not url:
            print("  no URL given, skipping.")
            continue
        selected[name] = {"issn": "", "publisher": "", "rss_url": url, "verified": None,
                          "note": "added via init, not yet verified", "homepage": ""}
        print(f"  Added. Check it with: rss-triage fetch --journal {json.dumps(name)}")

    feeds_path.parent.mkdir(parents=True, exist_ok=True)
    feeds_path.write_text(json.dumps(selected, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\nWrote {len(selected)} feeds to {feeds_path}")


# ------------------------------------------------------------------ 2. interests

def run_interests_intake() -> None:
    if config.INTERESTS_PATH.exists():
        print("\nCurrent interest fields:", ", ".join(interests.field_names()) or "(none)")
        if not _ask_yes_no("Replace or extend them?", default_yes=False):
            return
    print(
        "\n--- Step 2: research interest fields ---\n"
        "These are the areas new papers are matched against. How do you want to create them?\n"
        "  1. Type them myself\n"
        "  2. Extract from my CV (PDF/DOCX/TXT)\n"
        "  3. Extract from my publication list (.bib/.txt/.md/.pdf/.docx)\n"
        "  4. Extract from my ORCID iD (free, via OpenAlex)\n"
        "Options 2-4 use Claude (Sonnet) through your logged-in `claude` CLI; you review the result."
    )
    choice = _ask("Choice", default="1")
    hint = ""
    if choice in ("2", "3", "4"):
        hint = _ask("Anything to emphasize or skip? (optional, e.g. 'only my AI work')", default="")
    try:
        if choice == "2":
            path = Path(_ask("Path to your CV").strip('"'))
            fields = interests.extract_fields(interests.read_document(path), "CV", hint=hint)
        elif choice == "3":
            path = Path(_ask("Path to your publication list").strip('"'))
            fields = interests.extract_fields(interests.read_document(path), "publication list", hint=hint)
        elif choice == "4":
            text = interests.orcid_works_text(_ask("ORCID iD (0000-0000-0000-0000)"))
            fields = interests.extract_fields(text, "publication list", hint=hint)
        else:
            fields = interests.manual_fields()
    except (OSError, SystemExit) as e:
        print(f"\nCould not extract fields: {e}\nFalling back to typing them.")
        fields = interests.manual_fields()
    append = config.INTERESTS_PATH.exists() and _ask_yes_no("Add to the existing fields (instead of replacing)?", True)
    if fields:
        interests.write_fields(fields, append=append)
        print("Tip: open config/interests.md and sharpen the Include/Exclude lines; "
              "Exclude near-misses is what stops vocabulary-only matches.")


# ------------------------------------------------------------------ 3. preferences

def run_preferences_intake(preferences_path=None) -> None:
    preferences_path = preferences_path or config.PREFERENCES_PATH
    print("\n--- Step 3 (optional): scoring preferences ---\n"
          "Your fields say WHAT you read. Preferences say what makes a paper a must-read "
          "(e.g. 'field experiments only', 'skip opinion pieces'). Skippable; you can "
          "write config/preferences.md later.")
    if preferences_path.exists():
        if not _ask_yes_no(f"{preferences_path} already exists. Replace it?", default_yes=False):
            print("Keeping existing preferences.md.")
            return
    elif not _ask_yes_no("Answer 4 short questions now?", default_yes=True):
        return

    lenses = _ask_bullets("\n1) The question you ask of every paper (not the topic). "
                          "E.g. 'does this change how I'd design a digital intervention'.")
    must_read = _ask_bullets("\n2) Must-read (score 1.5-2.0): specific topics + methods. "
                             "E.g. 'trust calibration in AI-assisted decisions, experiments only'.")
    moderate = _ask_bullets("\n3) Worth a look (score ~1.0): adjacent work.")
    not_relevant = _ask_bullets("\n4) Not for me (score 0), especially near-misses that share vocabulary.")
    method_prefs = _ask_bullets("\n5) Method or quality preferences (optional). "
                                "E.g. 'preregistered', 'N > 200', 'skip commentaries'.")

    lines = ["# Paper-scoring preferences\n",
             "Read as plain text into every Haiku/Sonnet prompt, next to config/interests.md. "
             "Edit freely; no code change needed.\n"]

    def _section(heading: str, bullets: list[str]) -> None:
        lines.append(f"\n## {heading}\n")
        lines.extend(f"- {b}" for b in bullets) if bullets else lines.append("- (not specified)")

    _section("Core lenses", lenses)
    _section("Score 1.5-2.0 (must-read) territory", must_read)
    _section("Score ~1.0 (moderately relevant) territory", moderate)
    _section("Score 0 (not relevant) territory", not_relevant)
    if method_prefs:
        _section("Method and quality preferences", method_prefs)
    lines.append("\n## Notes for the scoring model\n\n"
                 "- Use the full 0.00-2.00 range as a continuous scale, not three buckets.\n"
                 "- Weigh actual subject matter over surface vocabulary overlap.")
    preferences_path.parent.mkdir(parents=True, exist_ok=True)
    preferences_path.write_text("\n".join(lines), encoding="utf-8")
    print(f"\nWrote {preferences_path}")


def print_next_steps() -> None:
    print(
        "\n--- Next ---\n"
        "  rss-triage doctor          # what is installed, what is missing, what to do next\n"
        "  rss-triage fetch           # pull papers from your feeds\n"
        "  rss-triage run             # full daily pipeline (local filter -> Haiku -> Sonnet -> Notion -> audio brief)\n"
        "Optional: rss-triage scope (label papers in the terminal), rss-triage notion-setup (ranking board),\n"
        "          rss-triage tts-setup (voice models), rss-triage youtube-auth (private YouTube playlist).\n"
        "See HOWTO.md for each."
    )


def add_arguments(parser: argparse.ArgumentParser) -> None:
    g = parser.add_mutually_exclusive_group()
    g.add_argument("--feeds-only", action="store_true", help="only the feed-selection step")
    g.add_argument("--interests-only", action="store_true", help="only the interest-fields step")
    g.add_argument("--preferences-only", action="store_true", help="only the preferences interview")


def run(args: argparse.Namespace) -> int:
    config.ensure_data_dirs()
    only = args.feeds_only or args.interests_only or args.preferences_only
    try:
        if args.feeds_only or not only:
            run_feed_intake()
        if args.interests_only or not only:
            run_interests_intake()
        if args.preferences_only or not only:
            run_preferences_intake()
    except (EOFError, KeyboardInterrupt):
        print("\nOnboarding interrupted. Steps already finished are saved; re-run `rss-triage init` to continue.")
        return 1
    print_next_steps()
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    add_arguments(parser)
    return run(parser.parse_args())


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""Stage 0 — Intake: one-time interactive setup.

Two things a fresh clone needs before any other stage can run, and neither of
which can be guessed on the user's behalf: which feeds to watch, and what
"interesting" means to this particular reader. Both are written as plain
config files (config/feeds.json, config/preferences.md) that stay editable by
hand afterward — intake is a starting point, not a locked-in answer.

The preferences interview is deliberately structured, not a single free-text
box: "describe your interests" tends to produce either nothing usable or
generic boilerplate. Asking for concrete score-2/score-0 examples up front is
what makes Stage 4's scoring prompt (which reads this file verbatim) able to
draw a real boundary instead of guessing at one.

Usage:
    rss-triage init
    rss-triage init --feeds-only
    rss-triage init --preferences-only
"""
from __future__ import annotations

import argparse
import json
import sys

from . import config

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stdin.reconfigure(encoding="utf-8", errors="replace")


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


def run_feed_intake(feeds_path=None) -> None:
    feeds_path = feeds_path or config.FEEDS_PATH
    if feeds_path.exists():
        if not _ask_yes_no(f"{feeds_path} already exists. Replace it?", default_yes=False):
            print("Keeping existing feeds.json.")
            return

    example = json.loads(config.FEEDS_EXAMPLE_PATH.read_text(encoding="utf-8"))
    names = list(example.keys())

    print(f"\n{len(names)} example feeds are bundled (psych/HCI/decision-science journals).")
    for i, name in enumerate(names, 1):
        verified = "" if example[name].get("verified") else "  (unverified — publisher blocks bots)"
        print(f"  {i:>2}. {name}{verified}")

    print(
        "\nPick which to include: comma-separated numbers, 'all', or 'none' "
        "(you can always edit config/feeds.json by hand, or add custom feeds now)."
    )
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
                idx = int(part)
                if 1 <= idx <= len(names):
                    name = names[idx - 1]
                    selected[name] = example[name]
                else:
                    print(f"  skipping out-of-range: {part}")
            except ValueError:
                print(f"  skipping unrecognized selection: {part}")

    print("\nAdd a custom RSS/Atom feed now? (leave name blank to stop)")
    while True:
        name = _ask("Journal/site name (blank to finish)")
        if not name:
            break
        url = _ask(f"RSS/Atom URL for {name!r}")
        if not url:
            print("  no URL given, skipping.")
            continue
        selected[name] = {
            "issn": "", "publisher": "", "rss_url": url,
            "verified": False, "note": "added via init, not yet verified", "homepage": "",
        }
        print(
            f"  Added (unverified). Run `rss-triage discover-feeds \"{name}\"` "
            "to confirm it parses, or `rss-triage fetch --journal " + json.dumps(name) + "` to try it directly."
        )

    feeds_path.parent.mkdir(parents=True, exist_ok=True)
    feeds_path.write_text(json.dumps(selected, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\nWrote {len(selected)} feeds to {feeds_path}")


def run_preferences_intake(preferences_path=None) -> None:
    preferences_path = preferences_path or config.PREFERENCES_PATH
    if preferences_path.exists():
        if not _ask_yes_no(f"{preferences_path} already exists. Replace it?", default_yes=False):
            print("Keeping existing preferences.md.")
            return

    print(
        "\n--- Preferences interview ---\n"
        "This builds config/preferences.md, read verbatim into every scoring "
        "prompt in Stages 3-5. Be concrete — vague answers produce vague "
        "scores. You can hand-edit this file any time after."
    )

    lenses = _ask_bullets(
        "\n1) What are the 1-3 core lenses you read papers through? Not the "
        "topic — the actual question you're asking of each paper. "
        "E.g. 'does this change how I'd design a digital intervention'."
    )
    must_read = _ask_bullets(
        "\n2) Score 1.5-2.0 (must-read) territory. Be specific enough that a "
        "paper sharing only a keyword with this wouldn't qualify. "
        "E.g. 'human trust calibration in AI-assisted clinical decisions, "
        "field experiments only'."
    )
    moderate = _ask_bullets(
        "\n3) Score ~1.0 (moderately relevant) territory — adjacent work "
        "worth surfacing but not central to your interest."
    )
    not_relevant = _ask_bullets(
        "\n4) Score 0 (not relevant) territory — especially near-misses: "
        "things that share vocabulary with #2 but aren't actually about it. "
        "This is the signal that keeps a scoring model from over-including."
    )

    lines = ["# Paper-scoring preferences\n"]
    lines.append(
        "Edited directly — read as plain text into every Haiku/Sonnet/Opus "
        "scoring prompt. No code change needed to update these criteria; "
        "just edit this file and re-run.\n"
    )
    def _section(heading: str, bullets: list[str]) -> None:
        lines.append(f"\n## {heading}\n")
        if bullets:
            lines.extend(f"- {b}" for b in bullets)
        else:
            lines.append("- (not specified)")

    _section("Core lenses", lenses)
    _section("Score 1.5-2.0 (must-read) territory", must_read)
    _section("Score ~1.0 (moderately relevant) territory", moderate)
    _section("Score 0 (not relevant) territory", not_relevant)
    lines.append(
        "\n## Notes for the scoring model\n\n"
        "- Use the full 0.00-2.00 range as a continuous scale, not three buckets.\n"
        "- Weigh actual subject matter over surface vocabulary overlap."
    )

    preferences_path.parent.mkdir(parents=True, exist_ok=True)
    preferences_path.write_text("\n".join(lines), encoding="utf-8")
    print(f"\nWrote {preferences_path}")
    print(
        "Next: `rss-triage fetch` to pull real entries, then `rss-triage scope` "
        "to bootstrap labels — your first labeling session is also a test of "
        "whether these preferences actually match your in-the-moment judgment."
    )


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--feeds-only", action="store_true", help="only run the feed-selection step")
    parser.add_argument("--preferences-only", action="store_true", help="only run the preferences interview")


def run(args: argparse.Namespace) -> int:
    config.ensure_data_dirs()
    do_feeds = not args.preferences_only
    do_prefs = not args.feeds_only
    try:
        if do_feeds:
            run_feed_intake()
        if do_prefs:
            run_preferences_intake()
    except (EOFError, KeyboardInterrupt):
        print("\nIntake interrupted -- nothing partial was written for the step in progress. Re-run `rss-triage init` to continue.")
        return 1
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    add_arguments(parser)
    return run(parser.parse_args())


if __name__ == "__main__":
    raise SystemExit(main())

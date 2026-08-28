#!/usr/bin/env python3
"""Stage 1 — Scope: interactive terminal labeler that bootstraps labels.jsonl.

Before Stage 2 has anything to train on, there is no model -- only a guess.
This is that guess: shows unlabeled entries from feed_entries.db (title,
journal, authors, abstract when the feed supplied one) in random order and
asks for a 3-way judgment against config/preferences.md. Framed in the PRD as
"ranking preferences based on guesses" -- early disagreements between what you
wrote in preferences.md (Stage 0) and what you actually label here are signal
to revise preferences.md, not just training data to accumulate.

Labels are appended to labels.jsonl immediately, so a session can be
interrupted (q, Ctrl-C, closed terminal) without losing progress, and re-run
later to keep going where it left off.

Usage:
    rss-triage scope              # label 25 papers
    rss-triage scope --n 50        # label 50 papers
    rss-triage scope --journal "Nature"
    rss-triage scope --stats       # print label counts, don't label
"""
from __future__ import annotations

import argparse
import json
import random
import re
import sqlite3
import sys
from datetime import datetime, timezone

from . import config

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stdin.reconfigure(encoding="utf-8", errors="replace")

AUTHORS_DISPLAY_MAX = 250  # some feeds (Tandfonline, ACM) pack full bios into
                           # the authors field; truncate for a readable prompt

LABEL_KEYS = {
    "1": "very_not_interesting",
    "n": "very_not_interesting",
    "2": "interesting",
    "i": "interesting",
    "3": "highly_relevant",
    "h": "highly_relevant",
}

TAG_RE = re.compile(r"<[^>]+>")


def clean_html(text):
    if not text:
        return ""
    text = TAG_RE.sub(" ", text)
    return re.sub(r"\s+", " ", text).strip()


def load_entries(db_path, journal_filter=None):
    con = sqlite3.connect(db_path)
    cur = con.cursor()
    query = "SELECT journal, entry_id, title, link, authors, published, summary FROM entries"
    params = ()
    if journal_filter:
        query += " WHERE journal = ?"
        params = (journal_filter,)
    cur.execute(query, params)
    rows = cur.fetchall()
    con.close()
    return rows


def load_labels(labels_path):
    labeled = {}
    if labels_path.exists():
        with labels_path.open("r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                rec = json.loads(line)
                labeled[(rec["journal"], rec["entry_id"])] = rec["label"]
    return labeled


def append_label(labels_path, rec):
    labels_path.parent.mkdir(parents=True, exist_ok=True)
    with labels_path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def print_tally(labeled, total_entries):
    counts = {"very_not_interesting": 0, "interesting": 0, "highly_relevant": 0}
    for label in labeled.values():
        counts[label] = counts.get(label, 0) + 1
    print("\n--- Label tally ---")
    for k, v in counts.items():
        print(f"  {k}: {v}")
    print(f"  total labeled: {len(labeled)} / {total_entries}")


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--n", type=int, default=25, help="how many papers to label this session (default 25)")
    parser.add_argument("--journal", type=str, default=None, help="restrict to a single journal")
    parser.add_argument("--stats", action="store_true", help="print label tally and exit, no labeling")


def run(args: argparse.Namespace) -> int:
    db_path = config.DB_PATH
    labels_path = config.LABELS_PATH

    if not db_path.exists():
        print(f"No database at {db_path}. Run `rss-triage fetch` first.", file=sys.stderr)
        return 1

    entries = load_entries(db_path, args.journal)
    labeled = load_labels(labels_path)

    if args.stats:
        print_tally(labeled, len(entries))
        return 0

    unlabeled = [e for e in entries if (e[0], e[1]) not in labeled]
    random.shuffle(unlabeled)
    session = unlabeled[: args.n]

    if not session:
        print("Nothing left to label" + (f" in {args.journal}" if args.journal else "") + ".")
        print_tally(labeled, len(entries))
        return 0

    print(f"{len(unlabeled)} unlabeled papers available. Labeling {len(session)} this session.")
    print("[1/n] very not interesting   [2/i] interesting   [3/h] highly relevant   [s]kip   [q]uit\n")

    session_count = 0
    for journal, entry_id, title, link, authors, published, summary in session:
        print("=" * 78)
        print(f"Journal:   {journal}")
        print(f"Title:     {title}")
        if authors:
            shown = authors if len(authors) <= AUTHORS_DISPLAY_MAX else authors[:AUTHORS_DISPLAY_MAX] + "..."
            print(f"Authors:   {shown}")
        if published:
            print(f"Published: {published}")
        abstract = clean_html(summary)
        if len(abstract) > 200:
            print(f"Abstract:  {abstract[:800]}")
        else:
            print("Abstract:  (none in feed)")
        print(f"Link:      {link}")

        while True:
            choice = input("\nLabel > ").strip().lower()
            if choice == "q":
                print_tally(load_labels(labels_path), len(entries))
                return 0
            if choice == "s":
                break
            if choice in LABEL_KEYS:
                rec = {
                    "journal": journal,
                    "entry_id": entry_id,
                    "title": title,
                    "link": link,
                    "label": LABEL_KEYS[choice],
                    "labeled_at": datetime.now(timezone.utc).isoformat(),
                }
                append_label(labels_path, rec)
                session_count += 1
                break
            print("Enter 1/n, 2/i, 3/h, s (skip), or q (quit).")
        print()

    print(f"Session done: {session_count} labeled.")
    print_tally(load_labels(labels_path), len(entries))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    add_arguments(parser)
    return run(parser.parse_args())


if __name__ == "__main__":
    raise SystemExit(main())

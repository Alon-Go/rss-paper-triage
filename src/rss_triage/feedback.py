#!/usr/bin/env python3
"""Fold reader corrections back into labels.jsonl -- the feedback loop that
makes Stage 2 actually improve past its Stage 1 cold-start labels.

Takes a JSON file of records shaped [{"link": ..., "revised_rank": <0-2>,
"abstract": <optional>}, ...] -- e.g. hand-written after reading a Stage 5
digest, or exported from the optional Notion plugin's "Revised Rank" column
-- and, for every record with a numeric revised_rank, writes a corrected
label to labels.jsonl keyed on (journal, entry_id) resolved via
feed_entries.db's link column. revised_rank uses the same 0-2 scale Stage 4
scores on, so it buckets the same way: < 0.67 -> very_not_interesting,
0.67-1.33 -> interesting, >= 1.33 -> highly_relevant. The raw revised_rank is
also kept on the label record for future regression use.

If a record's abstract is real (long, not feed junk) and the db's own summary
column is empty/short, that hand-verified abstract is written back to
feed_entries.db too -- free enrichment.

Usage:
    rss-triage feedback corrections.json
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from . import config

ABSTRACT_MIN = 30

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def bucket(revised_rank: float) -> str:
    if revised_rank < 0.67:
        return "very_not_interesting"
    if revised_rank < 1.33:
        return "interesting"
    return "highly_relevant"


def load_link_index(db_path):
    con = sqlite3.connect(db_path)
    cur = con.cursor()
    cur.execute("SELECT journal, entry_id, link, summary FROM entries")
    by_link = {}
    for journal, entry_id, link, summary in cur.fetchall():
        by_link[link] = (journal, entry_id, summary)
    con.close()
    return by_link


def load_existing_labels(labels_path):
    labels = {}
    if labels_path.exists():
        with labels_path.open("r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                rec = json.loads(line)
                labels[(rec["journal"], rec["entry_id"])] = rec
    return labels


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("corrections_file", type=str)


def run(args: argparse.Namespace) -> int:
    db_path = config.DB_PATH
    labels_path = config.LABELS_PATH

    rows = json.loads(Path(args.corrections_file).read_text(encoding="utf-8"))
    by_link = load_link_index(db_path)
    labels = load_existing_labels(labels_path)

    applied, skipped = 0, 0
    pending_abstracts = []  # (journal, entry_id, abstract, title) -- applied after labels are safely on disk
    for row in rows:
        link = row.get("link") or row.get("Link")
        revised_rank = row.get("revised_rank", row.get("Revised Rank"))
        name = row.get("name") or row.get("Name") or row.get("title") or "(untitled)"
        match = by_link.get(link)
        if not match:
            print(f"skip (no db match): {name}")
            skipped += 1
            continue
        journal, entry_id, db_summary = match

        if revised_rank is not None:
            label = bucket(float(revised_rank))
            key = (journal, entry_id)
            labels[key] = {
                "journal": journal,
                "entry_id": entry_id,
                "title": name,
                "link": link,
                "label": label,
                "revised_rank": revised_rank,
                "source": "feedback",
                "labeled_at": datetime.now(timezone.utc).isoformat(),
            }
            applied += 1
            print(f"applied rank={revised_rank} -> {label}: {name[:70]}")

        corrected_abstract = (row.get("abstract") or row.get("Abstract") or "").strip()
        if len(corrected_abstract) > ABSTRACT_MIN and len((db_summary or "").strip()) < ABSTRACT_MIN:
            pending_abstracts.append((journal, entry_id, corrected_abstract, name))

    # Labels are the primary payload -- write them before touching the db, so
    # lock contention on the abstract backfill below can't lose them.
    labels_path.parent.mkdir(parents=True, exist_ok=True)
    with labels_path.open("w", encoding="utf-8") as f:
        for rec in labels.values():
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    print(f"\nApplied {applied} revised ranks, skipped {skipped}. labels.jsonl now has {len(labels)} total labels.")

    abstracts_backfilled, abstract_failures = 0, 0
    for journal, entry_id, abstract, title in pending_abstracts:
        for attempt in range(6):
            try:
                con = sqlite3.connect(db_path, timeout=10)
                con.execute("UPDATE entries SET summary = ? WHERE journal = ? AND entry_id = ?", (abstract, journal, entry_id))
                con.commit()
                con.close()
                abstracts_backfilled += 1
                print(f"backfilled hand-verified abstract: {title[:70]}")
                break
            except sqlite3.OperationalError as e:
                if "locked" in str(e) and attempt < 5:
                    time.sleep(2 * (attempt + 1))
                    continue
                print(f"could not backfill abstract for {title[:70]!r}: {e}", file=sys.stderr)
                abstract_failures += 1
                break

    print(f"Backfilled {abstracts_backfilled} hand-verified abstracts ({abstract_failures} failed after retries).")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    add_arguments(parser)
    return run(parser.parse_args())


if __name__ == "__main__":
    raise SystemExit(main())

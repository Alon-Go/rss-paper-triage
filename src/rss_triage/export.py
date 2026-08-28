#!/usr/bin/env python3
"""Export a pipeline stage's JSON report as a flat, re-sorted/truncated list —
optionally reshaped for the optional Notion plugin's page-creation format.

Stage 2 (train), Stage 3 (filter-haiku), and Stage 4 (prioritize-sonnet) each
already write their own data/reports/*.json handoff file as a list of
per-paper records. This doesn't re-score anything — it just re-sorts/limits/
reshapes one of those files for external use (reviewing a shortlist outside
this repo, or feeding the optional Notion plugin).

Usage:
    rss-triage export --in surfaced.json --sort-by local_score --n 100
    rss-triage export --in prioritized.json --sort-by sonnet_score --n 30 --notion-format --out for_notion.json
"""
from __future__ import annotations

import argparse
import json

from . import config


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--in", dest="in_path", required=True,
                         help="report filename under data/reports/ (e.g. surfaced.json, prioritized.json)")
    parser.add_argument("--out", dest="out_path", default="export.json",
                         help="output filename, written under data/reports/")
    parser.add_argument("--sort-by", type=str, default=None,
                         help="numeric field to sort descending by (default: keep input order)")
    parser.add_argument("--n", type=int, default=None, help="keep only the top N after sorting")
    parser.add_argument("--notion-format", action="store_true",
                         help="reshape each record as {\"properties\": {...}} for the Notion plugin's create-page call")


def _to_notion_properties(record: dict) -> dict:
    score = record.get("sonnet_score", record.get("haiku_score", record.get("local_score")))
    props = {
        "Name": record.get("title", ""),
        "Journal": record.get("journal", ""),
        "Authors": record.get("authors", ""),
        "Abstract": record.get("abstract", ""),
        "Link": record.get("link", ""),
    }
    if score is not None:
        props["Score"] = round(float(score), 3)
    if record.get("uncertainty") is not None:
        props["Uncertainty"] = round(float(record["uncertainty"]), 3)
    return {"properties": props}


def run(args: argparse.Namespace) -> int:
    config.ensure_data_dirs()
    in_path = config.REPORTS_DIR / args.in_path
    out_path = config.REPORTS_DIR / args.out_path

    if not in_path.exists():
        print(f"No such report: {in_path}")
        return 1

    records = json.loads(in_path.read_text(encoding="utf-8"))
    if args.sort_by:
        records = sorted(records, key=lambda r: -(r.get(args.sort_by) or 0))
    if args.n:
        records = records[: args.n]

    out = [_to_notion_properties(r) for r in records] if args.notion_format else records
    out_path.write_text(json.dumps(out, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"Wrote {len(out)} records to {out_path}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    add_arguments(parser)
    return run(parser.parse_args())


if __name__ == "__main__":
    raise SystemExit(main())

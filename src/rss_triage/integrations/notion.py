"""Optional Notion plugin — off by default, no hardcoded database/schema.

A phone-friendly "rate next" review surface is genuinely useful for the Scope
(Stage 1) and feedback loop, but the pipeline is fully usable with zero
external services: local markdown/SQLite is the default and primary path,
not a fallback this plugin patches over. Enable this only if you want it, by
setting NOTION_TOKEN and NOTION_DATA_SOURCE_ID in .env (see .env.example).

Expected database schema (create this yourself in Notion — this plugin
never creates the database, only reads/writes rows in one you already made):

    Name (title), Journal (rich text), Authors (rich text), Abstract
    (rich text), Link (url), Score (number), Uncertainty (number),
    Revised Rank (number — you fill this in by hand, 0-2 scale matching
    Stage 4's score), Read (checkbox — optional, yours to add if useful).

Usage (via the CLI):
    rss-triage notion-push --in export.json          # create pages for new candidates, dedup on Link
    rss-triage notion-push --in export.json --dry-run
    rss-triage notion-pull-feedback --out corrections.json   # export Revised Rank -> feedback.py input
"""
from __future__ import annotations

import argparse
import json
import socket
import time
import urllib.error
import urllib.request

from .. import config

NOTION_API_BASE = "https://api.notion.com/v1"
RICH_TEXT_MAX = 2000  # Notion's per-text-object content cap
REQUEST_TIMEOUT_S = 30
REQUEST_GAP_S = 0.35  # stay comfortably under Notion's rate limit


class NotionError(Exception):
    def __init__(self, status, body):
        self.status = status
        self.body = body
        super().__init__(f"Notion API error {status}: {body}")


class NotionConnectionError(Exception):
    """Notion was unreachable (no network, DNS failure, timeout) — distinct
    from NotionError (a real HTTP response came back)."""


class NotionClient:
    def __init__(self, token: str, api_version: str = "2025-09-03"):
        if not token:
            raise RuntimeError(
                "NOTION_TOKEN not set. Copy .env.example to .env, fill in an "
                "internal integration token and NOTION_DATA_SOURCE_ID, or "
                "skip the Notion plugin entirely — it's optional."
            )
        self.token = token
        self.api_version = api_version

    def _request(self, path: str, method: str = "GET", body: dict | None = None) -> dict:
        url = f"{NOTION_API_BASE}{path}"
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(url, data=data, method=method)
        req.add_header("Authorization", f"Bearer {self.token}")
        req.add_header("Notion-Version", self.api_version)
        req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT_S) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            raise NotionError(e.code, e.read().decode("utf-8", errors="replace"))
        except urllib.error.URLError as e:
            raise NotionConnectionError(str(e.reason))
        except socket.timeout:
            raise NotionConnectionError(f"request timed out after {REQUEST_TIMEOUT_S}s")

    def query_data_source(self, data_source_id: str, filter_=None, sorts=None, page_size: int = 100) -> list[dict]:
        results = []
        cursor = None
        while True:
            body = {"page_size": page_size}
            if filter_:
                body["filter"] = filter_
            if sorts:
                body["sorts"] = sorts
            if cursor:
                body["start_cursor"] = cursor
            page = self._request(f"/data_sources/{data_source_id}/query", "POST", body)
            results.extend(page["results"])
            if page.get("has_more"):
                cursor = page["next_cursor"]
            else:
                break
        return results

    def create_page(self, data_source_id: str, properties: dict) -> dict:
        return self._request("/pages", "POST", {"parent": {"data_source_id": data_source_id}, "properties": properties})


def get_client() -> NotionClient:
    return NotionClient(config.NOTION_TOKEN)


def require_data_source_id() -> str:
    if not config.NOTION_DATA_SOURCE_ID:
        raise SystemExit("NOTION_DATA_SOURCE_ID not set in .env — see integrations/notion.py's docstring.")
    return config.NOTION_DATA_SOURCE_ID


def _rich_text(value) -> dict:
    return {"rich_text": [{"text": {"content": (value or "")[:RICH_TEXT_MAX]}}]}


def load_existing_links(client: NotionClient, data_source_id: str) -> set[str]:
    links = set()
    for page in client.query_data_source(data_source_id):
        url = page.get("properties", {}).get("Link", {}).get("url")
        if url:
            links.add(url)
    return links


def build_page_properties(record: dict) -> dict:
    props = record.get("properties", record)  # accept either export.py's {"properties": {...}} shape or a flat dict
    return {
        "Name": {"title": [{"text": {"content": (props.get("Name") or "")[:RICH_TEXT_MAX]}}]},
        "Journal": _rich_text(props.get("Journal")),
        "Authors": _rich_text(props.get("Authors")),
        "Abstract": _rich_text(props.get("Abstract")),
        "Link": {"url": props.get("Link") or None},
        "Score": {"number": props.get("Score")},
        "Uncertainty": {"number": props.get("Uncertainty")},
    }


def push(records: list[dict], dry_run: bool = False) -> tuple[int, int, int]:
    client = get_client()
    data_source_id = require_data_source_id()
    print("Fetching existing Links from Notion for dedup...")
    existing_links = load_existing_links(client, data_source_id)
    print(f"{len(existing_links)} existing rows in the Notion database.")

    pushed, skipped, failed = 0, 0, 0
    for record in records:
        props = record.get("properties", record)
        link = props.get("Link")
        name = props.get("Name", "(untitled)")
        if link and link in existing_links:
            skipped += 1
            continue
        if dry_run:
            print(f"[dry-run] would create: {name}")
            pushed += 1
            continue
        try:
            client.create_page(data_source_id, build_page_properties(record))
            pushed += 1
            print(f"created: {name}")
        except (NotionError, NotionConnectionError) as e:
            failed += 1
            print(f"FAILED: {name} -- {e}")
        time.sleep(REQUEST_GAP_S)
    return pushed, skipped, failed


def pull_feedback() -> list[dict]:
    """Every row with a Revised Rank set, shaped for feedback.py's input format."""
    client = get_client()
    data_source_id = require_data_source_id()
    out = []
    for page in client.query_data_source(data_source_id):
        props = page.get("properties", {})
        revised_rank = props.get("Revised Rank", {}).get("number")
        if revised_rank is None:
            continue
        link_prop = props.get("Link", {})
        title_prop = props.get("Name", {})
        abstract_prop = props.get("Abstract", {})
        out.append({
            "link": link_prop.get("url"),
            "revised_rank": revised_rank,
            "name": "".join(t.get("plain_text", "") for t in title_prop.get("title", [])),
            "abstract": "".join(t.get("plain_text", "") for t in abstract_prop.get("rich_text", [])),
        })
    return out


def add_push_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--in", dest="in_path", default="export.json", help="report filename under data/reports/")
    parser.add_argument("--dry-run", action="store_true")


def run_push(args: argparse.Namespace) -> int:
    in_path = config.REPORTS_DIR / args.in_path
    if not in_path.exists():
        print(f"No such report: {in_path} -- run `rss-triage export --notion-format` first.")
        return 1
    records = json.loads(in_path.read_text(encoding="utf-8"))
    pushed, skipped, failed = push(records, dry_run=args.dry_run)
    print(f"\nDone. Pushed {pushed}, skipped {skipped} duplicates, {failed} failed.")
    return 0


def add_pull_feedback_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--out", dest="out_path", default="notion_corrections.json", help="written under data/reports/")


def run_pull_feedback(args: argparse.Namespace) -> int:
    config.ensure_data_dirs()
    rows = pull_feedback()
    out_path = config.REPORTS_DIR / args.out_path
    out_path.write_text(json.dumps(rows, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"Wrote {len(rows)} revised-rank rows to {out_path}. Fold them in with:\n  rss-triage feedback {out_path}")
    return 0

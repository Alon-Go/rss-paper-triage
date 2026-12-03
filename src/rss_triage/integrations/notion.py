"""Notion ranking board (optional): rate papers on your phone, ratings train the local model.

Off until NOTION_TOKEN and NOTION_DATA_SOURCE_ID are set in .env. The
pipeline works without it (rank in the terminal with `rss-triage scope`).

One-time setup (see HOWTO.md for screenshots-free steps):
1. https://www.notion.so/profile/integrations -> New integration (internal) -> copy the secret.
2. Put it in .env as NOTION_TOKEN=...   (never commit .env)
3. In Notion, open the page that should hold the board -> ... menu -> Connections -> add your integration.
4. rss-triage notion-setup --parent <that page's URL>
   -> creates the "Paper Ranking" database and writes NOTION_DATA_SOURCE_ID to .env.

Board columns (created by notion-setup):
    Name, Score (Sonnet 0-2), Why, Fields (your interest fields), My Rating
    (you: Must read / Interesting / Not relevant), Read (checkbox), Journal,
    Published, Authors, Abstract, Link, Local Score, In Brief (date it was read out).

The pipeline only ever CREATES rows and fills `In Brief`; it never changes
My Rating, Read, or anything you add. `sync-ratings` reads My Rating (or a
legacy numeric "Revised Rank" column) back into data/labels.jsonl.

Commands:
    rss-triage notion-setup --parent <page URL or id>
    rss-triage notion-push [--min-score 0.8] [--dry-run]
    rss-triage sync-ratings
"""
from __future__ import annotations

import argparse
import json
import re
import socket
import time
import urllib.error
import urllib.request

from .. import config, interests, store

NOTION_API_BASE = "https://api.notion.com/v1"
NOTION_VERSION = "2025-09-03"
RICH_TEXT_MAX = 2000
REQUEST_TIMEOUT_S = 30
REQUEST_GAP_S = 0.35  # Notion allows ~3 requests/second

RATING_OPTIONS = [("Must read", "green", 2.0), ("Interesting", "yellow", 1.0), ("Not relevant", "gray", 0.0)]
RATING_VALUE = {name: value for name, _, value in RATING_OPTIONS}


class NotionError(Exception):
    def __init__(self, status, body):
        self.status, self.body = status, body
        super().__init__(f"Notion API error {status}: {body[:400]}")


class NotionConnectionError(Exception):
    """Notion unreachable (network, DNS, timeout), as opposed to an HTTP error."""


class NotionClient:
    def __init__(self, token: str):
        if not token:
            raise SystemExit("NOTION_TOKEN not set in .env. See `rss-triage notion-setup -h` or HOWTO.md.")
        self.token = token

    def _request(self, path: str, method: str = "GET", body: dict | None = None) -> dict:
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(f"{NOTION_API_BASE}{path}", data=data, method=method)
        req.add_header("Authorization", f"Bearer {self.token}")
        req.add_header("Notion-Version", NOTION_VERSION)
        req.add_header("Content-Type", "application/json")
        for attempt in range(4):
            try:
                with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT_S) as resp:
                    return json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as e:
                if e.code == 429 and attempt < 3:
                    time.sleep(float(e.headers.get("Retry-After", 2)))
                    continue
                raise NotionError(e.code, e.read().decode("utf-8", errors="replace"))
            except urllib.error.URLError as e:
                raise NotionConnectionError(str(e.reason))
            except socket.timeout:
                raise NotionConnectionError(f"timed out after {REQUEST_TIMEOUT_S}s")
        raise NotionError(429, "rate limited")

    def query(self, data_source_id: str, filter_=None) -> list[dict]:
        results, cursor = [], None
        while True:
            body = {"page_size": 100}
            if filter_:
                body["filter"] = filter_
            if cursor:
                body["start_cursor"] = cursor
            page = self._request(f"/data_sources/{data_source_id}/query", "POST", body)
            results.extend(page["results"])
            if not page.get("has_more"):
                return results
            cursor = page["next_cursor"]

    def create_page(self, data_source_id: str, properties: dict) -> dict:
        return self._request("/pages", "POST", {"parent": {"type": "data_source_id", "data_source_id": data_source_id},
                                              "properties": properties})

    def update_page(self, page_id: str, properties: dict) -> dict:
        return self._request(f"/pages/{page_id}", "PATCH", {"properties": properties})

    def create_database(self, parent_page_id: str, title: str, properties: dict) -> dict:
        return self._request("/databases", "POST", {
            "parent": {"type": "page_id", "page_id": parent_page_id},
            "title": [{"type": "text", "text": {"content": title}}],
            "initial_data_source": {"properties": properties},
        })


def configured() -> str | None:
    """None when ready, else what is missing."""
    if not config.env("NOTION_TOKEN"):
        return "NOTION_TOKEN missing in .env"
    if not config.env("NOTION_DATA_SOURCE_ID"):
        return "NOTION_DATA_SOURCE_ID missing (run rss-triage notion-setup --parent <page>)"
    return None


def client() -> NotionClient:
    return NotionClient(config.env("NOTION_TOKEN"))


def _text(value) -> dict:
    return {"rich_text": [{"text": {"content": (value or "")[:RICH_TEXT_MAX]}}]}


def _plain(prop: dict) -> str:
    t = prop.get("type")
    return "".join(x.get("plain_text", "") for x in prop.get(t, []) if isinstance(x, dict)) if t in ("title", "rich_text") else ""


PAGE_ID_RE = re.compile(r"([0-9a-fA-F]{8}-?[0-9a-fA-F]{4}-?[0-9a-fA-F]{4}-?[0-9a-fA-F]{4}-?[0-9a-fA-F]{12})$")


def page_id_from(url_or_id: str) -> str:
    """Page id from a Notion URL (…/Title-<32 hex>?pvs=4) or a bare id, dashed or not."""
    path = url_or_id.strip().split("?")[0].split("#")[0].rstrip("/")
    m = PAGE_ID_RE.search(path)
    if not m:
        raise SystemExit(f"Could not find a Notion page id in {url_or_id!r}")
    raw = m.group(1).replace("-", "").lower()
    return f"{raw[:8]}-{raw[8:12]}-{raw[12:16]}-{raw[16:20]}-{raw[20:]}"


# ------------------------------------------------------------------ setup

def schema() -> dict:
    field_opts = [{"name": n[:100]} for n in interests.field_names()]
    return {
        "Name": {"title": {}},
        "Score": {"number": {"format": "number"}},
        "My Rating": {"select": {"options": [{"name": n, "color": c} for n, c, _ in RATING_OPTIONS]}},
        "Read": {"checkbox": {}},
        "Fields": {"multi_select": {"options": field_opts}},
        "Why": {"rich_text": {}},
        "Journal": {"select": {}},
        "Published": {"date": {}},
        "Authors": {"rich_text": {}},
        "Abstract": {"rich_text": {}},
        "Link": {"url": {}},
        "Local Score": {"number": {"format": "number"}},
        "In Brief": {"date": {}},
    }


def add_setup_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--parent", required=True, help="URL or id of a Notion page shared with your integration")
    parser.add_argument("--title", default="Paper Ranking")


def run_setup(args: argparse.Namespace) -> int:
    c = client()
    parent = page_id_from(args.parent)
    try:
        db = c.create_database(parent, args.title, schema())
    except NotionError as e:
        if e.status in (403, 404):
            print("Notion can't see that page. Open it in Notion -> ... -> Connections -> add your integration, then retry.")
        else:
            print(e)
        return 1
    ds = (db.get("data_sources") or [{}])[0].get("id")
    if not ds:
        print(f"Created the database but got no data source id back: {json.dumps(db)[:300]}")
        return 1
    config.set_env_var("NOTION_DATA_SOURCE_ID", ds)
    print(f"Created '{args.title}': {db.get('url', '')}\nSaved NOTION_DATA_SOURCE_ID to .env.\n"
          "Suggested views (add in Notion, they can't be created by the API):\n"
          "  - 'To rate' : filter My Rating is empty, sort Score descending (gallery view works well on a phone)\n"
          "  - 'Ranked'  : sort My Rating, then Score\n"
          "  - one view per field: filter Fields contains <field>")
    return 0


# ------------------------------------------------------------------ push

def page_properties(p: dict) -> dict:
    props = {
        "Name": {"title": [{"text": {"content": (p.get("title") or "(untitled)")[:RICH_TEXT_MAX]}}]},
        "Score": {"number": round(float(p["score"]), 2) if p.get("score") is not None else None},
        "Why": _text(p.get("score_why")),
        "Fields": {"multi_select": [{"name": f[:100]} for f in p.get("fields") or []]},
        "Journal": {"select": {"name": re.sub(r",", " ", p.get("journal") or "Unknown")[:100]}},
        "Authors": _text(p.get("authors")),
        "Abstract": _text(p.get("abstract")),
        "Link": {"url": p.get("link") or None},
    }
    if p.get("local_score") is not None:
        props["Local Score"] = {"number": round(float(p["local_score"]), 3)}
    date = _iso_date(p.get("published"))
    if date:
        props["Published"] = {"date": {"start": date}}
    return props


def _iso_date(raw: str | None) -> str | None:
    if not raw:
        return None
    from email.utils import parsedate_to_datetime
    m = re.match(r"\d{4}-\d{2}-\d{2}", raw)
    if m:
        return m.group(0)
    try:
        return parsedate_to_datetime(raw).date().isoformat()
    except (TypeError, ValueError):
        return None


def push(min_score: float, dry_run: bool = False) -> tuple[int, int, int]:
    ds = config.env("NOTION_DATA_SOURCE_ID")
    c = client()
    conn = store.connect()
    known = store.notion_keys(conn)
    rows = [r for r in store.paper_rows(conn, "c.score >= ?", (min_score,)) if (r["journal"], r["entry_id"]) not in known]
    if rows:   # links already on the board (e.g. added by hand, or a reset local db)
        existing = {(pg["properties"].get("Link") or {}).get("url"): pg["id"] for pg in c.query(ds)}
    pushed = skipped = failed = 0
    for r in sorted(rows, key=lambda r: -r["score"]):
        if r["link"] in existing:
            store.mark_notion(conn, r["journal"], r["entry_id"], existing[r["link"]])
            skipped += 1
            continue
        if dry_run:
            print(f"[dry-run] {r['score']:.2f} {r['title'][:80]}")
            pushed += 1
            continue
        try:
            page = c.create_page(ds, page_properties(r))
            store.mark_notion(conn, r["journal"], r["entry_id"], page["id"])
            pushed += 1
            print(f"added {r['score']:.2f}  {r['title'][:80]}")
        except (NotionError, NotionConnectionError) as e:
            failed += 1
            print(f"FAILED {r['title'][:60]}: {e}")
        time.sleep(REQUEST_GAP_S)
    conn.close()
    return pushed, skipped, failed


def add_push_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--min-score", type=float, default=None, help="default: settings notion.push_min_score")
    parser.add_argument("--dry-run", action="store_true")


def run_push(args: argparse.Namespace) -> int:
    why = configured()
    if why:
        print(f"Notion not configured: {why}. Skipping.")
        return 0
    min_score = args.min_score if args.min_score is not None else config.settings()["notion"]["push_min_score"]
    pushed, skipped, failed = push(min_score, args.dry_run)
    print(f"Notion: {pushed} added, {skipped} already there, {failed} failed.")
    return 1 if failed and not pushed else 0


def refresh_scores(conn, keys: list[tuple[str, str]]) -> int:
    """After a re-score (e.g. a field catch-up), update Score / Why / Fields on rows
    already on the board. Only pipeline-owned columns are touched. Returns pages updated."""
    if configured() or not keys:
        return 0
    pages = store.notion_keys(conn)
    c, n = client(), 0
    for j, e in keys:
        page_id = pages.get((j, e))
        rows = store.paper_rows(conn, "e.journal = ? AND e.entry_id = ?", (j, e)) if page_id else []
        if not rows or rows[0].get("score") is None:
            continue
        props = page_properties(rows[0])
        try:
            c.update_page(page_id, {k: props[k] for k in ("Score", "Why", "Fields")})
            n += 1
        except (NotionError, NotionConnectionError) as err:
            print(f"Notion update failed for {rows[0]['title'][:60]}: {err}")
        time.sleep(REQUEST_GAP_S)
    if n:
        print(f"Notion: updated {n} existing rows.")
    return n


def mark_in_brief(link_to_page: dict, date: str) -> None:
    """Sets In Brief on the pages read out in today's brief. Errors are printed, never raised."""
    if configured():
        return
    c = client()
    for page_id in link_to_page.values():
        try:
            c.update_page(page_id, {"In Brief": {"date": {"start": date}}})
            time.sleep(REQUEST_GAP_S)
        except (NotionError, NotionConnectionError) as e:
            print(f"Notion In Brief update failed: {e}")


# ------------------------------------------------------------------ ratings -> labels

def pull_ratings() -> list[dict]:
    """[{link, revised_rank, name, abstract}] for every rated row."""
    out = []
    for page in client().query(config.env("NOTION_DATA_SOURCE_ID")):
        props = page.get("properties", {})
        rating = ((props.get("My Rating") or {}).get("select") or {}).get("name")
        value = RATING_VALUE.get(rating)
        if value is None:   # legacy numeric column from older boards
            value = (props.get("Revised Rank") or {}).get("number")
        if value is None:
            continue
        out.append({"link": (props.get("Link") or {}).get("url"), "revised_rank": value,
                    "name": _plain(props.get("Name") or {}), "abstract": _plain(props.get("Abstract") or {})})
    return out


def add_sync_arguments(parser: argparse.ArgumentParser) -> None:
    pass


def run_sync(args: argparse.Namespace) -> int:
    why = configured()
    if why:
        print(f"Notion not configured: {why}. Skipping rating sync.")
        return 0
    from .. import feedback
    config.ensure_data_dirs()
    try:
        rows = pull_ratings()
    except (NotionError, NotionConnectionError) as e:
        print(f"Could not read ratings from Notion: {e}")
        return 1
    path = config.REPORTS_DIR / "notion_ratings.json"
    path.write_text(json.dumps(rows, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"{len(rows)} rated papers on the board.")
    if not rows:
        return 0
    return feedback.run(argparse.Namespace(corrections_file=str(path), quiet=True))


# Back-compat names used by older docs
run_pull_feedback = run_sync
add_pull_feedback_arguments = add_sync_arguments

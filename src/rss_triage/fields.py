#!/usr/bin/env python3
"""Manage single interest fields, and follow a field up on its own.

Adding a field later has a catch: papers already screened under your old
fields were judged without it. `field add` therefore runs a CATCH-UP: it
scans the papers you already have (default: last 365 days), takes the ones
closest to the new field, and has Sonnet score them with the new field in
view. Optionally it also searches OpenAlex once for recent papers on the
field that your feeds never carried.

A field marked `Follow-up: separate` is tracked on its own:
- it gets its own morning episode (`brief-DATE-<field>.mp3`, same YouTube /
  Spotify target as the main brief) whenever it has new papers,
- its papers stay out of the main brief,
- `field status` shows its ranked papers and writes data/reports/field-<name>.md.
On the Notion board, filter `Fields contains <field>` for the same list.

Usage:
    rss-triage field list
    rss-triage field add "Loneliness and AI companions" --draft "how chatbots affect loneliness, esp. older adults" --separate
    rss-triage field add "Sleep" --include "insomnia; circadian rhythm" --exclude "sleep apnea surgery" --no-catchup
    rss-triage field follow "Sleep" --separate        # or --main to fold it back into the main brief
    rss-triage field catchup "Sleep" --k 60 --openalex 50
    rss-triage field status "Sleep"
    rss-triage field remove "Sleep"
"""
from __future__ import annotations

import argparse
import json
import sys
import urllib.parse
import urllib.request

import numpy as np

from . import config, interests, llm, store

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def _need_field(name: str) -> str:
    canon = interests.find_field(name)
    if not canon:
        raise SystemExit(f"No field named {name!r}. Existing: {', '.join(interests.field_names()) or '(none)'}")
    return canon


def _split(s: str | None) -> list[str]:
    return [i.strip() for i in (s or "").split(";") if i.strip()]


# ------------------------------------------------------------------ add / draft

DRAFT_SYSTEM = ("You define research interest fields used to filter new journal papers for one researcher. "
                "Respond with exactly the JSON requested.")


def draft_field(name: str, draft: str, model: str = interests.EXTRACT_MODEL) -> dict:
    """Opus turns a name + a sentence into description / include / exclude."""
    existing = interests.prompt_block() or "(none yet)"
    prompt = (
        f'Define the research interest field "{name}" for this researcher. Their own words: "{draft or name}".\n'
        "Output ONLY a JSON object: "
        '{"description": "<one sentence>", "include": ["<specific subtopic, method or population>", ...], '
        '"exclude": ["<near-miss that shares vocabulary but is not wanted>", ...]}\n'
        "4 to 8 include items, concrete enough that a paper sharing only a keyword would not qualify. "
        "1 to 3 exclude items. Do not duplicate what the existing fields below already cover; "
        "use exclude items to mark the boundary with them where they overlap.\n\n"
        f"EXISTING FIELDS:\n{existing}\n"
    )
    final = llm.run_claude(prompt, model, DRAFT_SYSTEM, timeout_s=300)
    parsed = llm.extract_json_object((final or {}).get("result")) or {}
    if not parsed.get("include"):
        raise SystemExit("Could not draft the field (is `claude` installed and logged in?). "
                         "Pass --include/--exclude yourself instead.")
    return {"name": name, "description": parsed.get("description", ""),
            "include": [str(i) for i in parsed.get("include", [])],
            "exclude": [str(i) for i in parsed.get("exclude", [])]}


def run_add(args) -> int:
    if interests.find_field(args.name):
        print(f"A field named {args.name!r} already exists. Edit config/interests.md, or `field remove` it first.")
        return 1
    if args.include:
        field = {"name": args.name, "description": args.description or "", "include": _split(args.include),
                 "exclude": _split(args.exclude)}
    else:
        print(f"Drafting the field with {args.model}...")
        field = draft_field(args.name, args.draft or args.description or "", args.model)
        if args.description:
            field["description"] = args.description
        field["exclude"] += _split(args.exclude)
    field["separate"] = args.separate
    text = interests.render([field])
    print("\n" + text[text.index("## "):])
    if not args.yes and input("Add this field? [Y/n] > ").strip().lower().startswith("n"):
        print("Not added.")
        return 1
    interests.save_fields(interests.all_fields() + [field])
    print(f"Added '{args.name}' to config/interests.md"
          + (" (followed up separately: own episode, out of the main brief)." if args.separate else "."))
    if args.no_catchup:
        print(f"Run `rss-triage field catchup \"{args.name}\"` when you want older papers checked against it.")
        return 0
    return run_catchup(argparse.Namespace(name=args.name, k=args.k, days=args.days, openalex=args.openalex,
                                          workers=args.workers, model=None))


def run_follow(args) -> int:
    name = _need_field(args.name)
    fields = interests.all_fields()
    for f in fields:
        if f["name"] == name:
            f["separate"] = args.separate
    interests.save_fields(fields)
    print(f"'{name}' is now " + ("followed up separately (own episode, out of the main brief)."
                                 if args.separate else "part of the main brief."))
    return 0


def run_remove(args) -> int:
    name = _need_field(args.name)
    interests.save_fields([f for f in interests.all_fields() if f["name"] != name])
    print(f"Removed '{name}'. Papers keep their old tag in the database and on the Notion board.")
    return 0


# ------------------------------------------------------------------ catch-up

def openalex_search(field: dict, days: int, n: int) -> int:
    """One OpenAlex search for recent works on the field; inserts them as papers. Returns how many were new."""
    from datetime import date, timedelta
    from .fetch import reconstruct_abstract
    query = " ".join([field["name"]] + field["include"][:3])
    params = config.openalex_params(search=query, per_page=str(min(n, 200)),
                                    filter=f"from_publication_date:{(date.today() - timedelta(days=days)).isoformat()}",
                                    select="id,doi,title,publication_date,authorships,primary_location,abstract_inverted_index")
    req = urllib.request.Request("https://api.openalex.org/works?" + urllib.parse.urlencode(params),
                                 headers={"User-Agent": config.USER_AGENT})
    with urllib.request.urlopen(req, timeout=30) as resp:
        works = json.load(resp).get("results", [])
    conn = store.connect()
    new = 0
    for w in works:
        if not w.get("title"):
            continue
        venue = (((w.get("primary_location") or {}).get("source") or {}).get("display_name")) or "OpenAlex"
        authors = ", ".join(a["author"]["display_name"] for a in (w.get("authorships") or [])[:6] if a.get("author"))
        cur = conn.execute(
            "INSERT OR IGNORE INTO entries (journal, issn, feed_url, entry_id, title, link, authors, published, summary,"
            " fetched_at, doi, abstract) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (venue, "", "openalex:search", w["id"], w["title"], w.get("doi") or w["id"], authors,
             w.get("publication_date") or "", "", store.now_iso(), (w.get("doi") or "").replace("https://doi.org/", ""),
             reconstruct_abstract(w.get("abstract_inverted_index"))))
        new += cur.rowcount
    conn.commit()
    conn.close()
    return new


def run_catchup(args) -> int:
    from . import local_filter, sonnet_prioritize
    name = _need_field(args.name)
    field = next(f for f in interests.all_fields() if f["name"] == name)
    if not config.DB_PATH.exists():
        print("No papers yet; run `rss-triage fetch` first. New papers will be judged with this field anyway.")
        return 0
    if args.openalex:
        try:
            print(f"Searching OpenAlex for recent papers on '{name}'...")
            print(f"  {openalex_search(field, args.days, args.openalex)} new papers added.")
        except Exception as e:  # noqa: BLE001  the search is a bonus; the local catch-up still runs
            print(f"  OpenAlex search failed ({e}); continuing with the papers you have.")

    conn = store.connect()
    marker = f"catchup:{interests.slug(name)}"
    done = store.judged_keys(conn, marker)
    entries = local_filter.load_entries(since=store.days_ago_iso(args.days))
    keys = [k for k in entries if k not in done]
    if not keys:
        print("Nothing to catch up on.")
        conn.close()
        return 0
    print(f"Comparing {len(keys)} papers from the last {args.days} days with '{name}' (local, CPU)...")
    emb = local_filter.embed_texts(entries[k]["text"] for k in keys)
    body = next(b for n, b in interests.load_fields() if n == name)
    _, sim = interests.field_similarity(emb, local_filter.embed_texts, [(name, body)])
    floor = config.settings()["pipeline"]["field_floor"]
    picked, seen = [], set()
    for i in np.argsort(-sim[:, 0]):
        if len(picked) >= args.k or sim[i, 0] < floor:
            break
        t = entries[keys[i]]["title"].lower().strip()
        if t not in seen:
            seen.add(t)
            picked.append(keys[i])
    tagged = {(r["journal"], r["entry_id"]) for r in store.paper_rows(conn, "c.score IS NOT NULL") if name in r["fields"]}
    todo = []
    for j, e in picked:
        if (j, e) not in tagged:
            todo += store.paper_rows(conn, "e.journal = ? AND e.entry_id = ?", (j, e))
    print(f"{len(picked)} papers are close to '{name}' (similarity >= {floor}); {len(todo)} need a Sonnet look.")
    if todo and not llm.claude_available():
        print("The `claude` CLI is not on PATH; can't score. Install Claude Code and log in.")
        conn.close()
        return 1
    model = args.model or config.settings()["pipeline"]["score_model"]
    scored, failed = sonnet_prioritize.score_papers(conn, todo, model, args.workers) if todo else (0, 0)
    for j, e in picked:
        store.record(conn, j, e, marker, model="local", why="catch-up candidate")
    print(f"Catch-up: {scored} scored, {failed} failed.")
    try:
        from .integrations import notion
        notion.refresh_scores(conn, [(p["journal"], p["entry_id"]) for p in todo])
    except Exception as e:  # noqa: BLE001
        print(f"(Notion refresh skipped: {e})")
    conn.close()
    return run_status(argparse.Namespace(name=name, n=10))


# ------------------------------------------------------------------ list / status

def field_papers(conn, name: str) -> list[dict]:
    rows = [r for r in store.paper_rows(conn, "c.score IS NOT NULL") if name in r["fields"]]
    return sorted(rows, key=lambda r: -r["score"])


def run_list(args) -> int:
    fields = interests.all_fields()
    if not fields:
        print("No interest fields yet. `rss-triage field add \"<name>\" --draft \"<a sentence>\"` or `rss-triage interests`.")
        return 1
    conn = store.connect() if config.DB_PATH.exists() else None
    for f in fields:
        n = len(field_papers(conn, f["name"])) if conn else 0
        last = store.last_brief_date(conn, interests.slug(f["name"])) if conn and f["separate"] else None
        mode = "separate" if f["separate"] else "main"
        print(f"- {f['name']}  [{mode}]  {n} scored papers" + (f", last own episode {last}" if last else ""))
    if conn:
        conn.close()
    return 0


def run_status(args) -> int:
    name = _need_field(args.name)
    sep = name in interests.separate_fields()
    conn = store.connect()
    rows = field_papers(conn, name)
    key = interests.slug(name) if sep else "main"
    briefed = store.briefed_keys(conn, key)
    last = store.last_brief_date(conn, key) if sep else None
    conn.close()
    lines = [f"# {name}", "",
             f"{len(rows)} papers scored for this field. Mode: {'followed up separately' if sep else 'main brief'}."
             + (f" Last own episode: {last}." if last else ""), ""]
    for r in rows[: args.n]:
        mark = " (in a brief)" if (r["journal"], r["entry_id"]) in briefed else ""
        lines.append(f"- **{r['score']:.2f}** [{r['title']}]({r['link']}) — *{r['journal']}*{mark}  \n  {r.get('score_why') or ''}")
    report = config.REPORTS_DIR / f"field-{interests.slug(name)}.md"
    config.ensure_data_dirs()
    report.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines[:3]))
    for r in rows[: args.n]:
        print(f"  {r['score']:.2f}  {r['title'][:90]}")
    print(f"\nFull list: {report}")
    return 0


# ------------------------------------------------------------------ CLI

def add_arguments(parser: argparse.ArgumentParser) -> None:
    sub = parser.add_subparsers(dest="action", required=True)

    sub.add_parser("list", help="fields, their mode, and paper counts").set_defaults(_field_run=run_list)

    a = sub.add_parser("add", help="add one field (Opus drafts it from a sentence), then catch up")
    a.add_argument("name")
    a.add_argument("--draft", help="a sentence in your words; Opus turns it into description/include/exclude")
    a.add_argument("--description")
    a.add_argument("--include", help="';'-separated; skips the Opus draft")
    a.add_argument("--exclude", help="';'-separated near-misses")
    a.add_argument("--separate", action="store_true", help="follow it up separately (own episode, out of the main brief)")
    a.add_argument("--no-catchup", action="store_true", help="don't scan older papers now")
    a.add_argument("--yes", action="store_true", help="add without asking")
    a.add_argument("--model", default=interests.EXTRACT_MODEL, help="model for drafting (default opus)")
    a.set_defaults(_field_run=run_add)

    f = sub.add_parser("follow", help="switch a field between separate follow-up and the main brief")
    f.add_argument("name")
    g = f.add_mutually_exclusive_group(required=True)
    g.add_argument("--separate", dest="separate", action="store_true")
    g.add_argument("--main", dest="separate", action="store_false")
    f.set_defaults(_field_run=run_follow)

    c = sub.add_parser("catchup", help="score older papers that fit this field")
    c.add_argument("name")
    c.add_argument("--model", default=None, help="default: settings pipeline.score_model")
    c.set_defaults(_field_run=run_catchup)

    for p in (a, c):
        p.add_argument("--k", type=int, default=40, help="max papers to look at (default 40)")
        p.add_argument("--days", type=int, default=365, help="how far back (default 365)")
        p.add_argument("--openalex", type=int, default=0, metavar="N",
                       help="also search OpenAlex once for up to N recent papers on the field")
        p.add_argument("--workers", type=int, default=3)

    s = sub.add_parser("status", help="ranked papers for one field (+ markdown report)")
    s.add_argument("name")
    s.add_argument("--n", type=int, default=15)
    s.set_defaults(_field_run=run_status)

    r = sub.add_parser("remove", help="delete a field from interests.md")
    r.add_argument("name")
    r.set_defaults(_field_run=run_remove)


def run(args: argparse.Namespace) -> int:
    return args._field_run(args)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    add_arguments(parser)
    return run(parser.parse_args())


if __name__ == "__main__":
    raise SystemExit(main())

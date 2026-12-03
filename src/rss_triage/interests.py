#!/usr/bin/env python3
"""Interest fields: the reader's research areas, in config/interests.md.

One `## Field name` heading per field, followed by a one-line description and
optional `Include:` / `Exclude:` lines (items separated by semicolons):

    ## Human trust in AI
    How people calibrate trust in and reliance on AI advice.
    Include: trust calibration; automation bias; reliance on AI recommendations
    Exclude: technical ML robustness with no human participants

Three consumers:
- the local model (Stage 2): before you have labels, papers are ranked by
  embedding similarity to these fields (cold start); after, each field still
  forwards its closest few papers so a narrow field is never crowded out.
- Haiku and Sonnet prompts: the fields are the yardstick, and Sonnet tags each
  paper with the fields it fits.
- the Notion board: a `Fields` multi-select, one option per field.

Ways to create the file (all end with you reviewing it):

    rss-triage interests --manual                       # type fields one by one
    rss-triage interests --from-cv path/to/cv.pdf        # extract with Claude (Opus)
    rss-triage interests --from-pubs pubs.bib            # publications list (.bib/.txt/.md/.pdf/.docx)
    rss-triage interests --orcid 0000-0002-1825-0097     # your works via OpenAlex (free)
    rss-triage interests --show                          # print the current fields

Add --append to merge into an existing file instead of replacing it, and
--yes to skip the confirmation prompt (for scripted / Claude Code use).
To add ONE field later and follow it up on its own, see `rss-triage field -h`.

A field can carry `Follow-up: separate`: it then gets its own morning
episode and report, and its papers stay out of the main brief.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

import numpy as np

from . import config, llm

HEADING_RE = re.compile(r"^##\s+(.+?)\s*$")
MAX_SOURCE_CHARS = 60000
EXTRACT_MODEL = "opus"   # reading a whole CV / publication list well is worth the stronger model

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

HEADER = """# Research interest fields

One `##` heading per field. The heading text becomes a tag (Notion `Fields`
column, Sonnet's field tags), so keep it short. Under it: one line saying what
the field is, then optional `Include:` and `Exclude:` lines with items
separated by semicolons. Exclude near-misses: topics that share vocabulary
with the field but are not what you want. Edit freely; every stage re-reads
this file on each run.
"""


# ------------------------------------------------------------------ parsing

def load_fields(path: Path | None = None) -> list[tuple[str, str]]:
    """[(name, body)] in file order; text before the first `##` is ignored."""
    path = path or config.INTERESTS_PATH
    if not path.exists():
        return []
    fields, name, lines = [], None, []
    for line in path.read_text(encoding="utf-8").splitlines():
        m = HEADING_RE.match(line)
        if m:
            if name:
                fields.append((name, "\n".join(lines).strip()))
            name, lines = m.group(1), []
        elif name is not None:
            lines.append(line)
    if name:
        fields.append((name, "\n".join(lines).strip()))
    return fields


def field_names(path: Path | None = None) -> list[str]:
    return [n for n, _ in load_fields(path)]


def render(fields: list[dict]) -> str:
    """fields: [{"name", "description", "include": [...], "exclude": [...]}] -> interests.md text."""
    out = [HEADER]
    for f in fields:
        out.append(f"## {f['name'].strip()}")
        if f.get("description"):
            out.append(f["description"].strip())
        if f.get("include"):
            out.append("Include: " + "; ".join(i.strip() for i in f["include"] if i.strip()))
        if f.get("exclude"):
            out.append("Exclude: " + "; ".join(i.strip() for i in f["exclude"] if i.strip()))
        if f.get("separate"):
            out.append("Follow-up: separate")
        out.append("")
    return "\n".join(out).rstrip() + "\n"


def parse_body(name: str, body: str) -> dict:
    f = {"name": name, "description": "", "include": [], "exclude": [], "separate": False}
    desc = []
    for line in body.splitlines():
        low = line.lower()
        if low.startswith("include:"):
            f["include"] += [i.strip(" .") for i in line.split(":", 1)[1].split(";") if i.strip(" .")]
        elif low.startswith("exclude:"):
            f["exclude"] += [i.strip(" .") for i in line.split(":", 1)[1].split(";") if i.strip(" .")]
        elif low.startswith("follow-up:"):
            f["separate"] = "separate" in low
        elif line.strip():
            desc.append(line.strip())
    f["description"] = " ".join(desc)
    return f


def prompt_block() -> str:
    return "\n\n".join(f"### {n}\n{_without_followup(b)}" for n, b in load_fields())


def _without_followup(body: str) -> str:
    return "\n".join(l for l in body.splitlines() if not l.lower().startswith("follow-up:"))


def all_fields(path: Path | None = None) -> list[dict]:
    return [parse_body(n, b) for n, b in load_fields(path)]


def separate_fields(path: Path | None = None) -> list[str]:
    return [f["name"] for f in all_fields(path) if f["separate"]]


def find_field(name: str) -> str | None:
    """Canonical spelling of a field name (case-insensitive), or None."""
    return {n.lower(): n for n in field_names()}.get(name.strip().lower())


def slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:40] or "field"


def save_fields(fields: list[dict]) -> None:
    config.INTERESTS_PATH.parent.mkdir(parents=True, exist_ok=True)
    config.INTERESTS_PATH.write_text(render(fields), encoding="utf-8")


def clean_tags(raw, names: list[str] | None = None) -> list[str]:
    """Only known field names, canonical spelling, no duplicates."""
    names = names if names is not None else field_names()
    canon = {n.lower(): n for n in names}
    out = []
    for t in raw if isinstance(raw, list) else []:
        n = canon.get(str(t).strip().lower())
        if n and n not in out:
            out.append(n)
    return out


# ------------------------------------------------------------------ similarity

def _positive_text(body: str) -> str:
    """Definition without Exclude lines: MiniLM has no negation, so embedding the
    exclusions would pull exactly those papers in."""
    return "\n".join(l for l in body.splitlines()
                     if not l.lower().startswith(("exclude:", "follow-up:"))).strip()


def _normalize(m):
    m = np.asarray(m, dtype=np.float32)
    m = m.reshape(1, -1) if m.ndim == 1 else m
    norms = np.linalg.norm(m, axis=1, keepdims=True)
    norms[norms == 0] = 1
    return m / norms


def field_similarity(paper_embs, embed_texts, fields=None):
    """(names, matrix[n_papers, n_fields]). Similarity to a field = mean of
    (similarity to the whole positive definition, best similarity to any single
    Include item): the first keeps one generic item from matching everything,
    the second keeps a narrow item from being diluted by the rest."""
    fields = fields if fields is not None else load_fields()
    papers = _normalize(paper_embs)
    names, cols = [], []
    for name, body in fields:
        whole = _normalize(embed_texts([f"{name}. {_positive_text(body)}"]))
        sim = (papers @ whole.T)[:, 0]
        items = parse_body(name, body)["include"]
        if items:
            item_sim = (papers @ _normalize(embed_texts(items)).T).max(axis=1)
            sim = (sim + item_sim) / 2
        names.append(name)
        cols.append(sim)
    matrix = np.stack(cols, axis=1) if cols else np.zeros((len(papers), 0))
    return names, matrix


# ------------------------------------------------------------------ source reading

def read_document(path: Path) -> str:
    """Plain text from .pdf / .docx / anything text-like."""
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        try:
            from pypdf import PdfReader
        except ImportError:
            raise SystemExit("Reading PDFs needs pypdf: pip install pypdf")
        return "\n".join((p.extract_text() or "") for p in PdfReader(str(path)).pages)
    if suffix == ".docx":
        with zipfile.ZipFile(path) as z:
            xml = z.read("word/document.xml").decode("utf-8", errors="replace")
        xml = re.sub(r"</w:p>", "\n", xml)
        return re.sub(r"<[^>]+>", "", xml)
    return path.read_text(encoding="utf-8", errors="replace")


def orcid_works_text(orcid: str, limit: int = 60) -> str:
    """Titles (+ abstracts where OpenAlex has them) of an author's recent works.
    Free OpenAlex filter queries, no key needed."""
    orcid = orcid.strip().removeprefix("https://orcid.org/")
    params = config.openalex_params(filter=f"author.orcid:{orcid}", sort="publication_date:desc",
                                    per_page=str(min(limit, 100)),
                                    select="title,publication_year,abstract_inverted_index,primary_location")
    url = "https://api.openalex.org/works?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"User-Agent": config.USER_AGENT})
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = json.load(resp)
    from .fetch import reconstruct_abstract
    lines = []
    for w in data.get("results", []):
        venue = ((w.get("primary_location") or {}).get("source") or {}).get("display_name") or ""
        abstract = reconstruct_abstract(w.get("abstract_inverted_index"))[:800]
        lines.append(f"- {w.get('title')} ({w.get('publication_year')}, {venue})\n  {abstract}".rstrip())
    if not lines:
        raise SystemExit(f"OpenAlex found no works for ORCID {orcid}. Check the id, or use --from-pubs.")
    return "PUBLICATIONS (most recent first):\n" + "\n".join(lines)


# ------------------------------------------------------------------ extraction

EXTRACT_SYSTEM = (
    "You turn a researcher's CV or publication list into a short list of research interest "
    "fields used to filter new journal papers for them. Respond with exactly the JSON requested."
)


def extract_prompt(source_text: str, kind: str, hint: str = "") -> str:
    return (
        f"Below is a researcher's {kind}. Infer the research interest fields that new papers "
        "should be matched against. Output ONLY a JSON object:\n"
        '{"fields": [{"name": "<2-5 words>", "description": "<one sentence>", '
        '"include": ["<specific subtopic, method or population>", ...], '
        '"exclude": ["<near-miss that shares vocabulary but is not wanted>", ...]}]}\n\n'
        "Rules:\n"
        "- 3 to 8 fields. Weight recent and repeated work over one-off items.\n"
        "- Fields are research questions or areas, not methods alone (a method can be an Include item).\n"
        "- 3 to 8 include items per field, concrete enough that a paper sharing only a keyword would not qualify.\n"
        "- 1 to 3 exclude items per field: adjacent topics that would otherwise match by vocabulary.\n"
        "- No personal details (names, employers, emails) in the output.\n"
        + (f"- The researcher adds: {hint}\n" if hint else "")
        + f"\n{kind.upper()}:\n{source_text[:MAX_SOURCE_CHARS]}\n"
    )


def extract_fields(source_text: str, kind: str, model: str = EXTRACT_MODEL, hint: str = "") -> list[dict]:
    try:
        final = llm.run_claude(extract_prompt(source_text, kind, hint), model, EXTRACT_SYSTEM, timeout_s=600)
    except llm.UsageLimitHit as e:
        raise SystemExit(f"Claude usage limit hit ({e.raw_message}). Try again later or use --manual.")
    except FileNotFoundError:
        raise SystemExit("The `claude` CLI is not installed or not on PATH. Use --manual, or install Claude Code.")
    if not final:
        raise SystemExit("Claude did not return a result (is `claude` installed and logged in?). Use --manual instead.")
    parsed = llm.extract_json_object(final.get("result"))
    fields = (parsed or {}).get("fields") or []
    fields = [f for f in fields if isinstance(f, dict) and f.get("name")]
    if not fields:
        raise SystemExit("Could not parse fields from Claude's reply. Try again or use --manual.")
    return fields


def manual_fields() -> list[dict]:
    print("\nEnter your research interest fields. Blank name to finish.\n"
          "Tip: one field per question you care about, e.g. 'Human trust in AI'.")
    fields = []
    while True:
        name = input("\nField name > ").strip()
        if not name:
            break
        desc = input("  One-line description > ").strip()
        inc = input("  Include (specific subtopics, ';'-separated) > ").strip()
        exc = input("  Exclude (near-misses, ';'-separated, optional) > ").strip()
        fields.append({"name": name, "description": desc,
                       "include": [i for i in inc.split(";") if i.strip()],
                       "exclude": [i for i in exc.split(";") if i.strip()]})
    return fields


def write_fields(fields: list[dict], append: bool = False, assume_yes: bool = False) -> bool:
    if append and config.INTERESTS_PATH.exists():
        existing = [parse_body(n, b) for n, b in load_fields()]
        known = {f["name"].lower() for f in existing}
        fields = existing + [f for f in fields if f["name"].lower() not in known]
    text = render(fields)
    print("\n" + text)
    if not assume_yes:
        target = config.INTERESTS_PATH
        verb = "Overwrite" if target.exists() and not append else "Write"
        if input(f"{verb} {target}? [Y/n] > ").strip().lower().startswith("n"):
            print("Not written.")
            return False
    config.INTERESTS_PATH.parent.mkdir(parents=True, exist_ok=True)
    config.INTERESTS_PATH.write_text(text, encoding="utf-8")
    print(f"Wrote {len(fields)} fields to {config.INTERESTS_PATH}. Edit it any time.")
    return True


# ------------------------------------------------------------------ CLI

def add_arguments(parser: argparse.ArgumentParser) -> None:
    src = parser.add_mutually_exclusive_group()
    src.add_argument("--manual", action="store_true", help="type fields interactively")
    src.add_argument("--from-cv", type=Path, metavar="FILE", help="CV (.pdf/.docx/.txt/.md)")
    src.add_argument("--from-pubs", type=Path, metavar="FILE", help="publication list (.bib/.txt/.md/.pdf/.docx)")
    src.add_argument("--orcid", metavar="ID", help="ORCID iD; works are read from OpenAlex")
    src.add_argument("--show", action="store_true", help="print the current fields and exit")
    parser.add_argument("--hint", default="", help="extra guidance for extraction, e.g. 'focus on my AI work, skip the 2010s'")
    parser.add_argument("--model", default=EXTRACT_MODEL, help=f"model for extraction (default {EXTRACT_MODEL})")
    parser.add_argument("--append", action="store_true", help="merge into the existing file instead of replacing it")
    parser.add_argument("--yes", action="store_true", help="write without asking")


def run(args: argparse.Namespace) -> int:
    if args.show:
        fields = load_fields()
        if not fields:
            print("No interest fields yet. Run `rss-triage interests --manual` (or --from-cv / --from-pubs / --orcid).")
            return 1
        for n, b in fields:
            print(f"## {n}\n{b}\n")
        return 0
    if args.from_cv or args.from_pubs:
        path = args.from_cv or args.from_pubs
        if not path.exists():
            print(f"No such file: {path}")
            return 1
        kind = "CV" if args.from_cv else "publication list"
        text = read_document(path)
        print(f"Read {len(text):,} characters from {path.name}; asking {args.model} for fields...")
        fields = extract_fields(text, kind, args.model, args.hint)
    elif args.orcid:
        print("Fetching your works from OpenAlex...")
        text = orcid_works_text(args.orcid)
        print(f"Got {text.count(chr(10) + '- ')+1} works; asking {args.model} for fields...")
        fields = extract_fields(text, "publication list", args.model, args.hint)
    else:
        fields = manual_fields()
    if not fields:
        print("No fields entered; nothing written.")
        return 1
    return 0 if write_fields(fields, append=args.append, assume_yes=args.yes) else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    add_arguments(parser)
    return run(parser.parse_args())


if __name__ == "__main__":
    raise SystemExit(main())

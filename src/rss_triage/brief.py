#!/usr/bin/env python3
"""Stage 5 — Morning audio brief: today's best papers as a short spoken episode.

1. Picks the top `brief.papers` (default 5) papers Sonnet scored at or above
   `brief.min_score` in the last `brief.lookback_days`, never repeating a
   paper from an earlier brief.
2. One Claude call (`brief.script_model`, default sonnet) writes a spoken
   script: for each paper the question, design, sample, main result with
   numbers, the main limit, and why it matters for your interest fields.
3. Kokoro TTS renders it locally (free, CPU; two alternating voices), ffmpeg
   masters one MP3 with a chapter per paper.
4. Optional: uploads to your private YouTube playlist (`rss-triage
   youtube-auth` first) and/or your Spotify podcast feed (`rss-triage
   podcast-setup` first), and stamps `In Brief` on the Notion board.

Fields marked `Follow-up: separate` (see `rss-triage field -h`) get their own
episode on days they have new papers, and stay out of the main one.

Output: data/briefs/YYYY-MM-DD/ (script.md, papers.json, brief-YYYY-MM-DD.mp3),
and data/briefs/YYYY-MM-DD/<field>/ for follow-up episodes.

Needs: `pip install -e ".[audio]"`, `rss-triage tts-setup` (downloads the
voice model, ~340 MB, once), and ffmpeg on PATH. Without them the script is
still written, and the command says what is missing.

Usage:
    rss-triage brief                  # build today's episodes (+ YouTube / Spotify if enabled)
    rss-triage brief --field "Sleep"  # only that field's follow-up episode
    rss-triage brief --script-only    # just write the script
    rss-triage brief --force          # rebuild today's episode
    rss-triage brief --no-upload
    rss-triage tts-setup              # download the Kokoro voice model
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import sqlite3
import subprocess
import sys
import urllib.request
from datetime import date

from . import config, interests, llm, paper_fetch, store

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

KOKORO_FILES = {
    "kokoro-v1.0.onnx": "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/kokoro-v1.0.onnx",
    "voices-v1.0.bin": "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/voices-v1.0.bin",
}
SAMPLE_RATE = 24000
TEXT_PER_PAPER = 6000
TAG_RE = re.compile(r"^\[(INTRO|ITEM|OUTRO)\]\s*$")
BANNED = re.compile(r"https?://|www\.|\bdelve\b|\bleverage\b|\blandscape\b", re.I)

SYSTEM_PROMPT = (
    "You write short spoken research briefings that a text-to-speech voice reads aloud. "
    "Plain spoken English, short sentences, concrete numbers. Output only the script."
)


# ------------------------------------------------------------------ selection

def brief_key(field: str | None) -> str:
    return interests.slug(field) if field else "main"


def select_papers(conn: sqlite3.Connection, n: int, min_score: float, lookback_days: int,
                  field: str | None = None, separate: list[str] | tuple = ()) -> list[dict]:
    """Main brief (field=None): best unbriefed papers, except those whose only fields are
    followed separately. Field brief: best papers tagged with `field`, unbriefed in that episode."""
    done = store.briefed_keys(conn, brief_key(field))
    rows = store.paper_rows(conn, "c.score >= ? AND c.judged_at >= ?", (min_score, store.days_ago_iso(lookback_days)))
    rows = [r for r in rows if (r["journal"], r["entry_id"]) not in done]
    if field:
        rows = [r for r in rows if field in r["fields"]]
    elif separate:
        rows = [r for r in rows if not r["fields"] or any(f not in separate for f in r["fields"])]
    rows.sort(key=lambda r: -r["score"])
    picked, titles = [], set()
    for r in rows:
        t = re.sub(r"\W+", " ", (r["title"] or "").lower()).strip()
        if t in titles:   # arXiv cross-lists, duplicate feeds
            continue
        titles.add(t)
        picked.append(r)
        if len(picked) >= n:
            break
    return picked


# ------------------------------------------------------------------ script

def build_prompt(papers: list[dict], s: dict, field: str | None = None) -> str:
    lo, hi = s["words_per_paper"]
    focus = (f"This is a dedicated follow-up episode on ONE field, '{field}': say so in the intro, and in each "
             "paper's last sentence relate it to that field specifically (and to the other papers in this episode "
             "when they connect).\n") if field else ""
    name = s.get("listener_name") or ""
    blocks = []
    for i, p in enumerate(papers, 1):
        blocks.append(
            f"### Paper {i}\nTitle: {p['title']}\nJournal: {p['journal']}\nAuthors: {p.get('authors') or ''}\n"
            f"Fits fields: {', '.join(p.get('fields') or []) or 'n/a'}\nWhy it was picked: {p.get('score_why') or ''}\n"
            f"Text ({p['_source']}):\n{p['_text'][:TEXT_PER_PAPER]}\n"
        )
    return (
        f"Write today's research audio brief ({date.today():%A, %B %d}) covering ALL {len(papers)} papers below, "
        "best first, for a researcher with these interest fields:\n"
        f"{interests.prompt_block() or '(no fields file)'}\n\n"
        + focus +
        "FORMAT (hard):\n"
        "- First line: [INTRO]. Then 25-40 words"
        + (f" greeting {name} by name," if name else ",")
        + " saying how many papers and the fields they touch.\n"
        "- Each paper starts with [ITEM] on its own line, then its text.\n"
        "- Last: [OUTRO] on its own line, then one short sign-off sentence.\n"
        f"- Per paper {lo}-{hi} words: shortened title, journal, first author ('Smith and colleagues'); the question; "
        "the design (sample size, population, experiment/survey/observational); the main result with its numbers; "
        "the main limit in one clause; one sentence on why it matters for the listener's fields. "
        "If the journal starts with arXiv, say once it is a preprint, not yet peer reviewed. "
        "If only the abstract is available, use only what it says; never invent numbers.\n"
        "STYLE (hard): spoken register; numbers rounded and written so a TTS reads them well "
        "('about four hundred participants', 'twelve percent'); no URLs, no brackets except the tags, "
        "no abbreviations a listener can't parse ('for example', not 'e.g.'); no filler transitions "
        "('moving on', 'next up'); no hype words (delve, leverage, landscape, groundbreaking).\n\n"
        + "\n".join(blocks)
    )


def parse_script(script: str) -> list[tuple[str, str]]:
    """[(section, text)] where section is INTRO / ITEM / OUTRO."""
    out, current, buf = [], "INTRO", []
    for raw in script.splitlines():
        line = raw.strip()
        m = TAG_RE.match(line)
        if m:
            if buf:
                out.append((current, " ".join(buf)))
            current, buf = m.group(1), []
        elif line and not line.startswith("#"):
            buf.append(line)
    if buf:
        out.append((current, " ".join(buf)))
    return out


def validate(script: str, n_papers: int, s: dict) -> list[str]:
    parts = parse_script(script)
    problems = []
    items = sum(1 for k, _ in parts if k == "ITEM")
    if items != n_papers:
        problems.append(f"expected {n_papers} [ITEM] blocks, got {items}")
    words = len(re.findall(r"[A-Za-z0-9']+", " ".join(t for _, t in parts)))
    lo, hi = s["words_per_paper"]
    if not (n_papers * lo * 0.7 <= words <= n_papers * hi * 1.3 + 80):
        problems.append(f"{words} words is outside the target range")
    if BANNED.search(script):
        problems.append("contains a URL or a banned word")
    return problems


def write_script(papers: list[dict], s: dict, field: str | None = None) -> str:
    prompt = build_prompt(papers, s, field)
    feedback = ""
    for attempt in range(2):
        final = llm.run_claude(prompt + feedback, s["script_model"], SYSTEM_PROMPT, timeout_s=600)
        script = ((final or {}).get("result") or "").strip()
        if not script:
            raise RuntimeError("Claude returned no script (usage limit or CLI not logged in?)")
        problems = validate(script, len(papers), s)
        if not problems:
            return script
        print(f"Script check (attempt {attempt + 1}): {'; '.join(problems)}")
        feedback = "\n\nYOUR PREVIOUS DRAFT HAD THESE PROBLEMS, FIX THEM: " + "; ".join(problems)
    return script   # usable even if imperfect


# ------------------------------------------------------------------ audio

def tts_ready() -> str | None:
    """None when audio can be rendered, else what is missing."""
    try:
        import kokoro_onnx  # noqa: F401
        import soundfile  # noqa: F401
    except ImportError:
        return 'audio extras not installed: pip install -e ".[audio]"'
    missing = [f for f in KOKORO_FILES if not (config.MODELS_DIR / f).exists()]
    if missing:
        return f"voice model missing ({', '.join(missing)}): run rss-triage tts-setup"
    if not shutil.which("ffmpeg"):
        return "ffmpeg not on PATH (Windows: winget install Gyan.FFmpeg; macOS: brew install ffmpeg; Linux: apt install ffmpeg)"
    return None


def _sentences(text: str) -> list[str]:
    out, buf = [], ""
    for p in re.split(r"(?<=[.!?])\s+", text.strip()):
        buf = f"{buf} {p}".strip()
        if len(buf) > 40:
            out.append(buf)
            buf = ""
    if buf:
        out.append(buf)
    return out


def render_audio(parts: list[tuple[str, str]], papers: list[dict], out_dir, s: dict):
    import numpy as np
    import soundfile as sf
    from kokoro_onnx import Kokoro

    kokoro = Kokoro(str(config.MODELS_DIR / "kokoro-v1.0.onnx"), str(config.MODELS_DIR / "voices-v1.0.bin"))
    voices = s["voices"]
    gap = np.zeros(int(SAMPLE_RATE * 0.25), dtype=np.float32)
    item_gap = np.zeros(int(SAMPLE_RATE * 1.5), dtype=np.float32)
    chapters, audio, t, n_item = [], [], 0.0, 0
    for section, text in parts:
        voice = voices["narrator"]
        if section == "ITEM":
            n_item += 1
            voice = voices["alt"] if n_item % 2 == 0 else voices["narrator"]
            title = papers[n_item - 1]["title"] if n_item <= len(papers) else f"Paper {n_item}"
        else:
            title = section.title()
        start = t
        for sentence in _sentences(text):
            lang = "en-gb" if voice.startswith("b") else "en-us"
            samples, sr = kokoro.create(sentence, voice=voice, speed=float(voices.get("speed", 1.0)), lang=lang)
            chunk = np.concatenate([np.asarray(samples, dtype=np.float32), gap])
            audio.append(chunk)
            t += len(chunk) / SAMPLE_RATE
        audio.append(item_gap)
        t += len(item_gap) / SAMPLE_RATE
        chapters.append((title, start, t))
    wav = out_dir / "brief.wav"
    sf.write(wav, np.concatenate(audio), SAMPLE_RATE)
    return wav, chapters


def master(wav, chapters, out_mp3, title: str) -> float:
    meta = [";FFMETADATA1", f"title={title}", "artist=Research Brief", "album=Research Brief"]
    for name, start, end in chapters:
        meta += ["[CHAPTER]", "TIMEBASE=1/1000", f"START={int(start * 1000)}", f"END={int(end * 1000)}",
                 "title=" + re.sub(r"[=;#\\\n]", " ", name)[:120]]
    metafile = wav.parent / "chapters.txt"
    metafile.write_text("\n".join(meta) + "\n", encoding="utf-8")
    r = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", str(wav), "-i", str(metafile),
                        "-map_metadata", "1", "-map_chapters", "1", "-af", "loudnorm=I=-16:TP=-1.5:LRA=11",
                        "-ar", "44100", "-ac", "1", "-c:a", "libmp3lame", "-b:a", "96k", "-id3v2_version", "3",
                        str(out_mp3)], capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0:
        raise RuntimeError(f"ffmpeg failed: {r.stderr[-600:]}")
    wav.unlink(missing_ok=True)
    return chapters[-1][2] if chapters else 0.0


def description(papers: list[dict], chapters) -> str:
    lines = []
    items = [c for c in chapters if c[0] not in ("Intro", "Outro")]
    for (title, start, _), p in zip(items, papers):
        m, sec = divmod(int(start), 60)
        lines.append(f"{m}:{sec:02d} {p['title'][:90]}")
    lines.append("")
    for p in papers:
        lines.append(f"- {p['title']} ({p['journal']}), score {p['score']:.2f}: {p['link']}")
    if chapters:
        lines.insert(0, "0:00 Intro")
    return "\n".join(lines)


# ------------------------------------------------------------------ CLI

def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--n", type=int, default=None, help="papers in the brief (default settings brief.papers)")
    parser.add_argument("--min-score", type=float, default=None)
    parser.add_argument("--field", default=None,
                        help="build only the episode for this separately followed field (default: main + every separate field)")
    parser.add_argument("--script-only", action="store_true", help="write the script, skip audio and upload")
    parser.add_argument("--no-upload", action="store_true", help="skip YouTube/Spotify even if enabled")
    parser.add_argument("--force", action="store_true", help="rebuild today's brief even if it exists")


def run(args: argparse.Namespace) -> int:
    """Main episode, then one episode per field marked `Follow-up: separate`
    (only on days that field has new papers)."""
    config.ensure_data_dirs()
    separate = interests.separate_fields()
    field = getattr(args, "field", None)
    if field:
        canon = interests.find_field(field)
        if not canon:
            print(f"No field named {field!r}.")
            return 1
        return build_episode(args, canon, separate)
    rc = build_episode(args, None, separate)
    for f in separate:
        print(f"\n----- follow-up episode: {f} -----")
        rc = build_episode(args, f, separate) or rc
    return rc


def build_episode(args: argparse.Namespace, field: str | None, separate: list[str]) -> int:
    s = config.settings()["brief"]
    today = date.today().isoformat()
    key = brief_key(field)
    out_dir = config.BRIEFS_DIR / today / ("" if not field else key)
    stem = f"brief-{today}" + (f"-{key}" if field else "")
    mp3 = out_dir / f"{stem}.mp3"
    title = (f"{field}: research brief {date.today():%a %d %b %Y}" if field
             else f"Research brief {date.today():%a %d %b %Y}")
    if mp3.exists() and not args.force:
        print(f"Already built: {mp3} (use --force to rebuild).")
        return _upload(mp3, out_dir, args, title)
    if not llm.claude_available():
        print("The `claude` CLI is not on PATH; the brief script needs it.")
        return 1

    conn = store.connect()
    min_score = args.min_score if args.min_score is not None else s["min_score"]
    papers = select_papers(conn, args.n or s["papers"], min_score, s["lookback_days"], field=field, separate=separate)
    if not papers:
        print(f"No new papers{' for ' + field if field else ''} scored high enough today."
              + ("" if field else " (Lower brief.min_score in config/settings.json?)"))
        conn.close()
        return 0
    for p in papers:
        p["_text"], p["_source"] = paper_fetch.get_or_fetch_text(conn, p["journal"], p["entry_id"], p["link"], p["abstract"])
    print(f"Writing a brief on {len(papers)} papers with {s['script_model']}...")
    out_dir.mkdir(parents=True, exist_ok=True)
    try:
        script = write_script(papers, s, field)
    except (RuntimeError, llm.UsageLimitHit) as e:
        print(f"Could not write the script: {e}")
        conn.close()
        return 1
    (out_dir / "script.md").write_text(script, encoding="utf-8")
    meta = [{k: v for k, v in p.items() if not k.startswith("_")} for p in papers]
    (out_dir / "papers.json").write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")
    (out_dir / "meta.json").write_text(json.dumps({"title": title, "field": field}), encoding="utf-8")
    print(f"Script: {out_dir / 'script.md'}")

    if args.script_only:
        conn.close()
        return 0
    missing = tts_ready()
    if missing:
        print(f"Audio skipped: {missing}. The script is saved; re-run `rss-triage brief --force` after fixing.")
        conn.close()
        return 0
    print("Rendering audio locally (Kokoro TTS)...")
    wav, chapters = render_audio(parse_script(script), papers, out_dir, s)
    seconds = master(wav, chapters, mp3, title)
    (out_dir / "description.txt").write_text(description(papers, chapters), encoding="utf-8")
    print(f"Audio: {mp3} ({seconds / 60:.1f} min)")

    for p in papers:
        store.mark_briefed(conn, p["journal"], p["entry_id"], today, key)
    pages = {(j, e): pid for (j, e), pid in store.notion_keys(conn).items()
             if any(p["journal"] == j and p["entry_id"] == e for p in papers) and pid}
    conn.close()
    try:
        from .integrations import notion
        notion.mark_in_brief(pages, today)
    except Exception as e:  # noqa: BLE001  Notion is optional; never fail the brief on it
        print(f"(Notion In Brief update skipped: {e})")
    return _upload(mp3, out_dir, args, title)


def _upload(mp3, out_dir, args, title: str) -> int:
    """Publishes to every enabled target (YouTube and/or Spotify podcast feed)."""
    if args.no_upload or args.script_only:
        return 0
    desc = (out_dir / "description.txt").read_text(encoding="utf-8") if (out_dir / "description.txt").exists() else ""
    rc = 0
    if config.settings()["youtube"]["enabled"]:
        from . import youtube
        url, err = youtube.publish(mp3, title, desc)
        if err:
            print(f"YouTube upload failed: {err}")
            rc = 1
        elif url:
            print(f"YouTube: {url}")
    if config.settings()["spotify"]["enabled"]:
        from . import podcast
        url, err = podcast.publish(mp3, title, desc)
        if err:
            print(f"Spotify podcast publish failed: {err}")
            rc = 1
        elif url:
            print(f"Podcast feed updated (Spotify picks it up within a few hours): {url}")
    return rc


# ------------------------------------------------------------------ tts-setup

def add_tts_setup_arguments(parser: argparse.ArgumentParser) -> None:
    pass


def run_tts_setup(args: argparse.Namespace) -> int:
    config.MODELS_DIR.mkdir(exist_ok=True)
    for name, url in KOKORO_FILES.items():
        dest = config.MODELS_DIR / name
        if dest.exists():
            print(f"{name}: already downloaded")
            continue
        print(f"Downloading {name} ...")
        tmp = dest.with_suffix(dest.suffix + ".part")
        with urllib.request.urlopen(url, timeout=60) as resp, open(tmp, "wb") as f:
            total = int(resp.headers.get("Content-Length") or 0)
            got = 0
            while chunk := resp.read(1 << 20):
                f.write(chunk)
                got += len(chunk)
                if total:
                    print(f"\r  {got / 1e6:.0f} / {total / 1e6:.0f} MB", end="", flush=True)
        tmp.replace(dest)
        print()
    missing = tts_ready()
    print("TTS ready." if not missing else f"Still missing: {missing}")
    return 0 if not missing else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    add_arguments(parser)
    return run(parser.parse_args())


if __name__ == "__main__":
    raise SystemExit(main())

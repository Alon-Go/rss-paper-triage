#!/usr/bin/env python3
"""Spotify (optional, instead of or alongside YouTube): the briefs as a podcast.

Spotify has no upload API for individuals. It reads podcasts from an RSS
feed you host. So this module keeps a podcast feed (feed.xml + cover.jpg +
the MP3s) in a folder and publishes it; you submit the feed URL to Spotify
for Creators ONCE, and every new brief then shows up in Spotify by itself
(Spotify re-reads the feed every few hours).

PRIVACY: unlike the private YouTube playlist, a podcast feed is PUBLIC.
Anyone with the URL can download the episodes, and Spotify lists the show.
The episodes contain paper summaries and your field names (and your name if
you set brief.listener_name). Use a neutral show title if that matters.

Hosting, pick one:
- github (default): a separate PUBLIC GitHub repo served by GitHub Pages.
  `podcast-setup --github-repo my-research-podcast` creates it with the `gh`
  CLI (`gh auth login` first). Each publish replaces the repo's single
  gh-pages commit (force push), so the repo never grows; only the newest
  `keep_episodes` (default 60) stay online.
- folder: any folder a web server already serves (your own site, a synced
  bucket). `podcast-setup --folder DIR --base-url https://...`

Then (once): https://creators.spotify.com -> Get started -> "I want to find an
existing show" / "Add your podcast" -> paste the feed URL -> enter the code
Spotify emails to `owner_email` -> done. The feed needs one episode first:
`rss-triage podcast-publish` uploads the briefs you already have.

Commands:
    rss-triage podcast-setup --github-repo NAME --owner-email you@x.org [--title "..."] [--replace-youtube]
    rss-triage podcast-setup --folder DIR --base-url URL --owner-email you@x.org
    rss-triage podcast-publish          # (re)publish every brief MP3 on disk; also run after editing the show info
"""
from __future__ import annotations

import argparse
import email.utils
import hashlib
import json
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from xml.sax.saxutils import escape, quoteattr

from . import config

CATALOG_PATH = config.DATA_DIR / "podcast_episodes.json"


def cfg() -> dict:
    return config.settings()["spotify"]


def configured() -> str | None:
    c = cfg()
    if not c["enabled"]:
        return "disabled in config/settings.json (spotify.enabled)"
    for key in ("publish_dir", "base_url", "owner_email"):
        if not c.get(key):
            return f"spotify.{key} not set (run rss-triage podcast-setup)"
    if not shutil.which("ffprobe"):
        return "ffprobe (part of ffmpeg) not on PATH"
    return None


def _publish_dir() -> Path:
    p = Path(cfg()["publish_dir"])
    return p if p.is_absolute() else config.REPO_ROOT / p


def _run(cmd: list[str], cwd: Path | None = None, check: bool = True) -> subprocess.CompletedProcess:
    r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if check and r.returncode != 0:
        raise RuntimeError(f"{' '.join(cmd[:3])} failed: {(r.stderr or r.stdout)[-400:]}")
    return r


# ------------------------------------------------------------------ feed

def make_cover(path: Path, title: str) -> None:
    """1400x1400 plain cover (Spotify/Apple need a square image). Replace cover.jpg with your own any time."""
    color = config.settings()["youtube"].get("color", "0x1f2a44")
    _run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i", f"color=c={color}:s=1400x1400",
          "-frames:v", "1", str(path)])


def duration_seconds(mp3: Path) -> int:
    out = _run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(mp3)]).stdout
    return int(float(out.strip() or 0))


def feed_xml(c: dict, episodes: list[dict]) -> str:
    base = c["base_url"].rstrip("/")
    items = []
    for ep in episodes:
        items.append(
            "    <item>\n"
            f"      <title>{escape(ep['title'])}</title>\n"
            f"      <description>{escape(ep['description'])}</description>\n"
            f"      <enclosure url={quoteattr(base + '/episodes/' + ep['file'])} length=\"{ep['bytes']}\" type=\"audio/mpeg\"/>\n"
            f"      <guid isPermaLink=\"false\">{escape(ep['guid'])}</guid>\n"
            f"      <pubDate>{ep['pub_date']}</pubDate>\n"
            f"      <itunes:duration>{ep['seconds']}</itunes:duration>\n"
            "      <itunes:explicit>false</itunes:explicit>\n"
            "    </item>")
    author = c.get("author") or c["title"]
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<rss version="2.0" xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd" '
        'xmlns:atom="http://www.w3.org/2005/Atom">\n  <channel>\n'
        f"    <title>{escape(c['title'])}</title>\n"
        f"    <link>{escape(base + '/')}</link>\n"
        f"    <atom:link href={quoteattr(base + '/feed.xml')} rel=\"self\" type=\"application/rss+xml\"/>\n"
        f"    <language>{escape(c.get('language') or 'en')}</language>\n"
        f"    <description>{escape(c.get('description') or 'Daily briefings on new research papers.')}</description>\n"
        f"    <itunes:author>{escape(author)}</itunes:author>\n"
        f"    <itunes:owner><itunes:name>{escape(author)}</itunes:name>"
        f"<itunes:email>{escape(c['owner_email'])}</itunes:email></itunes:owner>\n"
        f"    <itunes:image href={quoteattr(base + '/cover.jpg')}/>\n"
        '    <itunes:category text="Science"/>\n'
        "    <itunes:explicit>false</itunes:explicit>\n"
        + "\n".join(items) + "\n  </channel>\n</rss>\n"
    )


def write_site(c: dict, episodes: list[dict]) -> Path:
    site = _publish_dir()
    (site / "episodes").mkdir(parents=True, exist_ok=True)
    if not (site / "cover.jpg").exists():
        make_cover(site / "cover.jpg", c["title"])
    (site / ".nojekyll").write_text("", encoding="utf-8")   # serve files as-is on GitHub Pages
    (site / "index.html").write_text(
        f"<!doctype html><meta charset='utf-8'><title>{escape(c['title'])}</title>"
        f"<h1>{escape(c['title'])}</h1><p>Podcast feed: <a href='feed.xml'>feed.xml</a></p>", encoding="utf-8")
    (site / "feed.xml").write_text(feed_xml(c, episodes), encoding="utf-8")
    keep = {ep["file"] for ep in episodes}
    for f in (site / "episodes").glob("*.mp3"):
        if f.name not in keep:
            f.unlink()
    return site


def git_publish(site: Path) -> None:
    """Replace the gh-pages branch with one fresh commit of the site (no history growth)."""
    _run(["git", "checkout", "--orphan", "_publish"], cwd=site)
    _run(["git", "add", "-A"], cwd=site)
    _run(["git", "commit", "-q", "-m", f"Publish {datetime.now():%Y-%m-%d %H:%M}"], cwd=site)
    _run(["git", "branch", "-D", "gh-pages"], cwd=site, check=False)
    _run(["git", "branch", "-m", "gh-pages"], cwd=site)
    _run(["git", "push", "-q", "-f", "origin", "gh-pages"], cwd=site)


def feed_url() -> str:
    return cfg()["base_url"].rstrip("/") + "/feed.xml"


# ------------------------------------------------------------------ publish

def _load_catalog() -> list[dict]:
    return json.loads(CATALOG_PATH.read_text(encoding="utf-8")) if CATALOG_PATH.exists() else []


def add_episode(mp3: Path, title: str, description: str) -> bool:
    """Copy one MP3 into the site and the catalog. False if it was already there unchanged."""
    catalog = _load_catalog()
    guid = f"{mp3.stem}-{hashlib.sha256(mp3.read_bytes()).hexdigest()[:12]}"
    if any(ep["guid"] == guid for ep in catalog):
        return False
    catalog = [ep for ep in catalog if ep["file"] != mp3.name]   # a rebuilt episode replaces the old one
    dest = _publish_dir() / "episodes" / mp3.name
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(mp3, dest)
    catalog.append({"guid": guid, "file": mp3.name, "title": title, "description": description[:3900],
                    "bytes": mp3.stat().st_size, "seconds": duration_seconds(mp3),
                    "pub_date": email.utils.format_datetime(datetime.now(timezone.utc))})
    keep = int(cfg().get("keep_episodes") or 60)
    catalog = catalog[-keep:]
    config.ensure_data_dirs()
    CATALOG_PATH.write_text(json.dumps(catalog, indent=2, ensure_ascii=False), encoding="utf-8")
    return True


def sync() -> None:
    c = cfg()
    site = write_site(c, list(reversed(_load_catalog())))   # newest first
    if c.get("host", "github") == "github":
        git_publish(site)


def publish(mp3, title: str, description: str) -> tuple[str | None, str | None]:
    """(feed URL, error). Never raises."""
    why = configured()
    if why:
        return None, why
    try:
        add_episode(Path(mp3), title, description)
        sync()
        return feed_url(), None
    except Exception as e:  # noqa: BLE001
        return None, str(e)[:300]


# ------------------------------------------------------------------ setup

def add_setup_arguments(parser: argparse.ArgumentParser) -> None:
    where = parser.add_mutually_exclusive_group(required=True)
    where.add_argument("--github-repo", metavar="NAME", help="create a public GitHub Pages repo NAME with the gh CLI")
    where.add_argument("--folder", metavar="DIR", help="a folder your web server already serves (needs --base-url)")
    parser.add_argument("--base-url", help="public URL of --folder (e.g. https://example.org/podcast)")
    parser.add_argument("--owner-email", required=True, help="Spotify emails a verification code here (goes in the public feed)")
    parser.add_argument("--title", default="Research Brief", help="show title (public)")
    parser.add_argument("--author", default="", help="show author (public); default: the title")
    parser.add_argument("--replace-youtube", action="store_true", help="turn YouTube uploads off")


def run_setup(args: argparse.Namespace) -> int:
    print("Note: a podcast feed is PUBLIC (episodes downloadable by anyone with the URL, show listed on Spotify).")
    updates = {"enabled": True, "owner_email": args.owner_email, "title": args.title, "author": args.author}
    if args.folder:
        if not args.base_url:
            print("--folder needs --base-url (the public URL that serves that folder).")
            return 1
        updates.update(host="folder", publish_dir=str(Path(args.folder).resolve()), base_url=args.base_url.rstrip("/"))
    else:
        if not shutil.which("gh"):
            print("The GitHub CLI `gh` is needed: https://cli.github.com, then `gh auth login`.")
            return 1
        try:
            owner = _run(["gh", "api", "user", "--jq", ".login"]).stdout.strip()
        except RuntimeError as e:
            print(f"`gh` is not logged in ({e}). Run `gh auth login`.")
            return 1
        site = config.DATA_DIR / "podcast-site"
        site.mkdir(parents=True, exist_ok=True)
        exists = _run(["gh", "repo", "view", f"{owner}/{args.github_repo}"], check=False).returncode == 0
        if not exists:
            _run(["gh", "repo", "create", args.github_repo, "--public",
                  "--description", "Podcast feed for my daily research briefs (rss-paper-triage)"])
            print(f"Created public repo github.com/{owner}/{args.github_repo}")
        if not (site / ".git").exists():
            _run(["git", "init", "-q"], cwd=site)
            _run(["git", "remote", "add", "origin", f"https://github.com/{owner}/{args.github_repo}.git"], cwd=site)
        updates.update(host="github", publish_dir=str(site), base_url=f"https://{owner}.github.io/{args.github_repo}")
    config.save_settings({"spotify": updates})
    if args.replace_youtube:
        config.save_settings({"youtube": {"enabled": False}})
        print("YouTube uploads turned off.")
    c = cfg()
    write_site(c, list(reversed(_load_catalog())))
    if c["host"] == "github":
        git_publish(_publish_dir())
        owner_repo = c["base_url"].split("//", 1)[1].replace(".github.io/", "/")
        r = _run(["gh", "api", "-X", "POST", f"repos/{owner_repo}/pages",
                  "-f", "source[branch]=gh-pages", "-f", "source[path]=/"], check=False)
        if r.returncode != 0 and "already" not in (r.stdout + r.stderr).lower():
            print(f"Could not switch on GitHub Pages automatically: {(r.stdout + r.stderr)[-200:]}\n"
                  f"Turn it on by hand: repo Settings -> Pages -> Branch: gh-pages / (root).")
    print(f"\nFeed URL: {feed_url()}\n"
          "Next:\n"
          "  1. rss-triage podcast-publish      # put the briefs you already have online (Spotify needs one episode)\n"
          "  2. Wait ~1 minute, open the feed URL in a browser to check it loads.\n"
          "  3. https://creators.spotify.com -> add an existing podcast -> paste the feed URL ->\n"
          f"     enter the code Spotify emails to {args.owner_email}.\n"
          "From then on, every brief appears on Spotify within a few hours.")
    return 0


def add_publish_arguments(parser: argparse.ArgumentParser) -> None:
    pass


def run_publish(args: argparse.Namespace) -> int:
    why = configured()
    if why:
        print(f"Spotify podcast not configured: {why}")
        return 1
    added = 0
    for mp3 in sorted(set(config.BRIEFS_DIR.rglob("brief-*.mp3")), key=lambda p: p.name):
        meta_file = mp3.parent / "meta.json"
        meta = json.loads(meta_file.read_text(encoding="utf-8")) if meta_file.exists() else {}
        desc_file = mp3.parent / "description.txt"
        desc = desc_file.read_text(encoding="utf-8") if desc_file.exists() else ""
        added += add_episode(mp3, meta.get("title") or "Research brief " + mp3.stem.removeprefix("brief-"), desc)
    sync()
    print(f"{added} new episodes; feed at {feed_url()}")
    return 0

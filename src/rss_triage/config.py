"""Shared paths, .env loading, and small config helpers.

The repo you cloned IS the runtime workspace — data/ and config/ live
alongside the source, gitignored per-file (see .gitignore) so a fresh clone
starts empty and each user's feeds/preferences/labels/db stay local to their
own checkout. This assumes you run the CLI from within the repo (e.g. via
`pip install -e .`, an editable install) — paths are derived from this file's
own location, not from the current working directory or a system install
location.
"""
from __future__ import annotations

import os
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]

CONFIG_DIR = REPO_ROOT / "config"
DATA_DIR = REPO_ROOT / "data"
REPORTS_DIR = DATA_DIR / "reports"
DIGESTS_DIR = DATA_DIR / "digests"

FEEDS_PATH = CONFIG_DIR / "feeds.json"
FEEDS_EXAMPLE_PATH = CONFIG_DIR / "feeds.example.json"
PREFERENCES_PATH = CONFIG_DIR / "preferences.md"
PREFERENCES_EXAMPLE_PATH = CONFIG_DIR / "preferences.example.md"

DB_PATH = DATA_DIR / "feed_entries.db"
LABELS_PATH = DATA_DIR / "labels.jsonl"

ENV_PATH = REPO_ROOT / ".env"

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36 "
    "RSSPaperTriage/1.0 (personal, non-commercial research use)"
)


def load_env(env_path: Path = ENV_PATH) -> None:
    """Tiny .env loader (KEY=VALUE lines) — no python-dotenv dependency."""
    if not env_path.exists():
        return
    for line in env_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip())


load_env()

# Identifies the caller to OpenAlex's free "polite pool" (higher rate limit,
# no other effect) — not a secret, and enrichment still works without it
# (just at the default, lower-priority rate limit).
OPENALEX_CONTACT_EMAIL = os.environ.get("OPENALEX_CONTACT_EMAIL", "").strip()

# Optional Notion plugin — see integrations/notion.py. Unset by default.
NOTION_TOKEN = os.environ.get("NOTION_TOKEN", "").strip()
NOTION_DATA_SOURCE_ID = os.environ.get("NOTION_DATA_SOURCE_ID", "").strip()


def ensure_data_dirs() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    DIGESTS_DIR.mkdir(parents=True, exist_ok=True)


def require_feeds_config() -> Path:
    if not FEEDS_PATH.exists():
        raise SystemExit(
            f"No {FEEDS_PATH} found. Run `rss-triage init` first (or copy "
            f"{FEEDS_EXAMPLE_PATH.name} to {FEEDS_PATH.name} yourself)."
        )
    return FEEDS_PATH


def require_preferences() -> Path:
    if not PREFERENCES_PATH.exists():
        raise SystemExit(
            f"No {PREFERENCES_PATH} found. Run `rss-triage init` first (or copy "
            f"{PREFERENCES_EXAMPLE_PATH.name} to {PREFERENCES_PATH.name} yourself)."
        )
    return PREFERENCES_PATH

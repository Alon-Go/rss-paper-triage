"""Shared paths, .env loading, settings, and small config helpers.

The repo you cloned IS the runtime workspace: data/ and config/ live
alongside the source, gitignored per-file (see .gitignore) so a fresh clone
starts empty and each user's feeds/interests/labels/db/secrets stay local to
their own checkout. Paths are derived from this file's location, so run the
CLI from an editable install (`pip install -e .`).
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]

CONFIG_DIR = REPO_ROOT / "config"
DATA_DIR = REPO_ROOT / "data"
REPORTS_DIR = DATA_DIR / "reports"
DIGESTS_DIR = DATA_DIR / "digests"
BRIEFS_DIR = DATA_DIR / "briefs"
MODELS_DIR = REPO_ROOT / "models"

FEEDS_PATH = CONFIG_DIR / "feeds.json"
FEEDS_EXAMPLE_PATH = CONFIG_DIR / "feeds.example.json"
INTERESTS_PATH = CONFIG_DIR / "interests.md"
INTERESTS_EXAMPLE_PATH = CONFIG_DIR / "interests.example.md"
PREFERENCES_PATH = CONFIG_DIR / "preferences.md"
PREFERENCES_EXAMPLE_PATH = CONFIG_DIR / "preferences.example.md"
SETTINGS_PATH = CONFIG_DIR / "settings.json"
SETTINGS_EXAMPLE_PATH = CONFIG_DIR / "settings.example.json"

DB_PATH = DATA_DIR / "feed_entries.db"
LABELS_PATH = DATA_DIR / "labels.jsonl"

ENV_PATH = REPO_ROOT / ".env"

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36 "
    "RSSPaperTriage/2.0 (personal, non-commercial research use)"
)


def load_env(env_path: Path | None = None) -> None:
    """Tiny .env loader (KEY=VALUE lines), no python-dotenv dependency.
    Real environment variables win over the file."""
    env_path = env_path or ENV_PATH
    if not env_path.exists():
        return
    for line in env_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def set_env_var(key: str, value: str, env_path: Path | None = None) -> None:
    """Write or replace KEY=value in .env (created if missing) and in os.environ.
    Used by setup commands (notion-setup, youtube-auth) so a user never has to
    paste a token by hand. .env is gitignored."""
    env_path = env_path or ENV_PATH
    lines = env_path.read_text(encoding="utf-8").splitlines() if env_path.exists() else []
    pattern = re.compile(rf"^\s*#?\s*{re.escape(key)}\s*=")
    out, done = [], False
    for line in lines:
        if pattern.match(line) and not done:
            out.append(f"{key}={value}")
            done = True
        else:
            out.append(line)
    if not done:
        out.append(f"{key}={value}")
    env_path.write_text("\n".join(out) + "\n", encoding="utf-8")
    os.environ[key] = value


load_env()


def env(key: str) -> str:
    return os.environ.get(key, "").strip()


# Identifies the caller to OpenAlex (not a secret). OPENALEX_API_KEY is optional:
# without one, everyone on your IP shares a small free daily budget.
OPENALEX_CONTACT_EMAIL = env("OPENALEX_CONTACT_EMAIL")
OPENALEX_API_KEY = env("OPENALEX_API_KEY")

# Optional Notion ranking board, see integrations/notion.py.
NOTION_TOKEN = env("NOTION_TOKEN")
NOTION_DATA_SOURCE_ID = env("NOTION_DATA_SOURCE_ID")


def openalex_params(**params) -> dict:
    """Query params for any api.openalex.org call: mailto + api_key when configured."""
    if OPENALEX_CONTACT_EMAIL:
        params.setdefault("mailto", OPENALEX_CONTACT_EMAIL)
    if OPENALEX_API_KEY:
        params.setdefault("api_key", OPENALEX_API_KEY)
    return params


# ---------------------------------------------------------------- settings

DEFAULT_SETTINGS = {
    "pipeline": {
        "window_days": 14,          # only papers fetched in the last N days are screened
        "max_surfaced": 150,        # cap on papers the local model forwards to Haiku per run
        "per_field_boost": 8,       # extra papers per interest field forwarded even if the classifier ranks them lower
        "field_floor": 0.35,        # minimum embedding similarity for that boost
        "target_recall": 0.9,
        "min_labels_for_classifier": 20,
        "screen_model": "haiku",
        "score_model": "sonnet",
    },
    "notion": {
        "push_min_score": 0.8,      # Sonnet score at or above this goes to the ranking board
    },
    "brief": {
        "enabled": True,
        "papers": 5,                # papers per morning brief
        "min_score": 1.0,           # Sonnet score floor for the brief
        "lookback_days": 7,         # papers scored in the last N days are eligible
        "script_model": "sonnet",   # opus = better prose, more usage
        "words_per_paper": [90, 140],
        "listener_name": "",        # optional: "Good morning, Dana."
        "voices": {"narrator": "af_heart", "alt": "am_michael", "speed": 1.0},
    },
    "youtube": {
        "enabled": False,
        "playlist_id": "",
        "privacy": "private",       # private | unlisted
        "color": "0x1f2a44",
    },
    "spotify": {                    # a podcast RSS feed Spotify reads (PUBLIC); see `rss-triage podcast-setup -h`
        "enabled": False,
        "host": "github",           # github (GitHub Pages repo) | folder (any web-served folder)
        "publish_dir": "",
        "base_url": "",
        "owner_email": "",          # Spotify sends the verification code here; appears in the feed
        "title": "Research Brief",
        "author": "",
        "description": "Daily briefings on new research papers.",
        "language": "en",
        "keep_episodes": 60,
    },
}


def _merge(base: dict, over: dict) -> dict:
    out = dict(base)
    for k, v in (over or {}).items():
        out[k] = _merge(base[k], v) if isinstance(v, dict) and isinstance(base.get(k), dict) else v
    return out


def settings() -> dict:
    """DEFAULT_SETTINGS overlaid with config/settings.json (optional, gitignored)."""
    if SETTINGS_PATH.exists():
        return _merge(DEFAULT_SETTINGS, json.loads(SETTINGS_PATH.read_text(encoding="utf-8")))
    return DEFAULT_SETTINGS


def save_settings(updates: dict) -> None:
    """Deep-merge updates into config/settings.json (creates it)."""
    current = json.loads(SETTINGS_PATH.read_text(encoding="utf-8")) if SETTINGS_PATH.exists() else {}
    SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
    SETTINGS_PATH.write_text(json.dumps(_merge(current, updates), indent=2), encoding="utf-8")


# ---------------------------------------------------------------- guards

def ensure_data_dirs() -> None:
    for d in (DATA_DIR, REPORTS_DIR, DIGESTS_DIR, BRIEFS_DIR):
        d.mkdir(parents=True, exist_ok=True)


def require_feeds_config() -> Path:
    if not FEEDS_PATH.exists():
        raise SystemExit(
            f"No {FEEDS_PATH} found. Run `rss-triage init` first (or copy "
            f"{FEEDS_EXAMPLE_PATH.name} to {FEEDS_PATH.name} yourself)."
        )
    return FEEDS_PATH


def reader_profile_text() -> str:
    """What the LLM stages judge against: interests.md (fields) plus the optional
    preferences.md (scoring guidance). At least one must exist."""
    parts = []
    if INTERESTS_PATH.exists():
        parts.append("RESEARCH INTEREST FIELDS:\n" + INTERESTS_PATH.read_text(encoding="utf-8"))
    if PREFERENCES_PATH.exists():
        parts.append("SCORING PREFERENCES:\n" + PREFERENCES_PATH.read_text(encoding="utf-8"))
    if not parts:
        raise SystemExit(
            "No config/interests.md or config/preferences.md. Run `rss-triage init` "
            "(or `rss-triage interests --manual`) first."
        )
    return "\n\n".join(parts)


# Back-compat for older modules
def require_preferences() -> Path:
    reader_profile_text()
    return PREFERENCES_PATH if PREFERENCES_PATH.exists() else INTERESTS_PATH

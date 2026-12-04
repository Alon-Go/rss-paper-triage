# CLAUDE.md — RSS Paper Triage

Guidance for Claude Code working in this repo. The user cloned it to get a
daily, personalized research feed: journal/arXiv RSS → local relevance model
→ Haiku screen → Sonnet score → Notion ranking board → morning audio brief
(optionally a private YouTube playlist or a Spotify podcast feed). README.md is the overview,
HOWTO.md the manual setup.

## When the user asks to install / set up / "get this running"

Follow this playbook (also available as `/onboard`, which runs it phase by phase). Do the steps you can do
yourself; for each step only the user can do, say exactly what to click and
wait. Run `rss-triage doctor` between steps: its "Next steps" list is the
source of truth for what is missing.

**You can do these yourself:**
1. Check Python ≥ 3.10 (`python --version`; on Windows also `py --version`),
   git, and ffmpeg (`ffmpeg -version`). The user may have nothing but Claude
   Code installed. For anything missing, say what it is for and offer the
   install command; run it after they agree: Windows `winget install
   Python.Python.3.12` / `winget install Git.Git` / `winget install Gyan.FFmpeg`;
   macOS `brew install python git ffmpeg` (Homebrew first if missing:
   https://brew.sh, the user runs its installer); Linux `sudo apt install
   python3 python3-venv git ffmpeg`. A fresh install is often not on PATH
   until a new terminal: use the full path (Windows:
   `%LOCALAPPDATA%\Programs\Python\Python312\python.exe`) or ask them to
   restart Claude Code in this folder and type `/onboard` again.
2. Create the venv and install: `python -m venv .venv`, then
   `.venv/Scripts/python -m pip install -e ".[audio,dev]"` (Windows) or
   `.venv/bin/python -m pip install -e ".[audio,dev]"`. Use that venv's
   `rss-triage` (`.venv/Scripts/rss-triage` / `.venv/bin/rss-triage`) for
   every command below.
3. `cp .env.example .env` if `.env` doesn't exist. Ask for the email to put
   in `OPENALEX_CONTACT_EMAIL` (not a secret, but personal: ask, don't guess).
4. Feeds: ask about their field, then write `config/feeds.json` from
   `config/feeds.example.json` (keep the same JSON shape; arXiv feeds are
   `https://rss.arxiv.org/rss/<category>`). Verify new ones with
   `rss-triage fetch --journal "<name>"`. `rss-triage init` is interactive;
   prefer writing the files directly since you can't answer its prompts.
5. Interest fields (`config/interests.md`): ask for ONE of: a CV path, a
   publication list path, an ORCID iD, or a description in their own words.
   - file/ORCID: `rss-triage interests --from-cv <path> --yes` (or
     `--from-pubs`, `--orcid`), optionally `--hint "<what to emphasize>"`.
   - own words, or if extraction fails: write the file yourself in the
     format of `config/interests.example.md` (`## Name`, one-line
     description, `Include:` and `Exclude:` lines, items separated by `;`).
   Extraction runs on Opus (`interests.EXTRACT_MODEL`) and can take a few
   minutes. Show the fields and ask them to confirm or adjust. Good fields are
   research questions, 3-8 of them, with concrete Include items and
   near-miss Exclude items. Never put personal details (name, employer,
   email) into the fields.
   To add ONE field later: `rss-triage field add "<name>" --draft "<their
   sentence>" --yes` (Opus drafts it, then a catch-up scores older papers;
   `--openalex 50` also searches OpenAlex). If they want a topic tracked on
   its own (own episode, out of the main brief), add `--separate`, or
   `rss-triage field follow "<name>" --separate` for an existing field.
6. Optional preferences: if they mention method or quality preferences
   ("only experiments", "skip commentaries"), write `config/preferences.md`
   following `config/preferences.example.md`.
7. Download the voice model: `rss-triage tts-setup` (~340 MB; tell them).
8. First run: `rss-triage fetch`, then `rss-triage run --no-brief --limit 20`
   and summarize what Sonnet ranked highest. Ask if it matches their taste;
   tune `config/interests.md` if not.
9. `pytest` should pass (offline tests).

**Only the user can do these (explain, then wait):**
- Logging in to Claude Code (already done if you're running) and having
  ffmpeg installed if it's missing (you may run `winget install Gyan.FFmpeg`
  / `brew install ffmpeg` after they agree).
- Notion: create an internal integration at
  https://www.notion.so/profile/integrations, paste the secret into `.env` as
  `NOTION_TOKEN=` themselves (do not ask them to paste secrets into the
  chat; if they do, write it to `.env` and don't repeat it), share a page
  with the integration (page `•••` → Connections), and give you the page
  link. Then you run `rss-triage notion-setup --parent "<link>"`.
- YouTube: Google Cloud project + YouTube Data API v3 + OAuth consent screen
  (External, add themselves as test user, then **Publish app**, otherwise
  tokens expire after 7 days) + Desktop OAuth client JSON. Then you run
  `rss-triage youtube-auth --client-secret <path>`; they sign in in the
  browser. HOWTO.md §7 has the click-path.
- Spotify (alternative to YouTube): Spotify has no upload API, so the brief
  becomes a podcast feed they register once. **Tell them first that the feed
  is public** (episodes downloadable by anyone with the URL; show listed on
  Spotify) and get a yes. They run `gh auth login`; then you run
  `rss-triage podcast-setup --github-repo <name> --owner-email <their email>`
  (+ `--replace-youtube` if Spotify replaces YouTube; ask for the email,
  it goes in the public feed), then `rss-triage podcast-publish`. Creating a
  public GitHub repo is outward-facing: confirm the repo name with them.
  They then add the feed URL at https://creators.spotify.com (HOWTO.md §7b).
- Scheduling: registering a daily task is persistent; confirm the time with
  them first, then run `scripts/schedule_windows.ps1 -At HH:MM` (Windows) or
  give them the cron line from HOWTO.md §8.

**At the end:** run `rss-triage doctor`, report what works and what is still
optional, and offer (don't just do it) to add this note to their global
`~/.claude/CLAUDE.md` so Claude knows about the tool from any folder:

```markdown
## Research paper triage
I use RSS Paper Triage at <repo path>: daily research papers -> local model
-> Haiku -> Sonnet -> Notion "Paper Ranking" board -> morning audio brief.
Commands: `rss-triage doctor`, `rss-triage run`, `rss-triage interests --show`,
`rss-triage field add "<name>" --draft "..." [--separate]`, `rss-triage field status "<name>"`.
To change what I get, edit <repo path>/config/interests.md.
```

## Secrets and personal data (hard rules)

- Secrets live only in `.env` (gitignored): `NOTION_TOKEN`,
  `GOOGLE_OAUTH_CLIENT_SECRET`, `GOOGLE_YOUTUBE_REFRESH_TOKEN`,
  `OPENALEX_API_KEY`. Never print their values, never write them anywhere
  else, never commit them. `config.set_env_var()` is the way code writes them.
- `.claude/settings.json` denies you reading `.env` on purpose. To set a
  value: `python -c "from rss_triage.config import set_env_var as s; s('OPENALEX_CONTACT_EMAIL', 'x@y.org')"`
  (with the venv's python). To check what is set without seeing values:
  `rss-triage doctor`.
- Personal files are gitignored too: `config/feeds.json`,
  `config/interests.md`, `config/preferences.md`, `config/settings.json`,
  everything under `data/` and `models/`, CVs (`*.pdf`, `*.docx`, `*.bib`),
  OAuth JSON files. `rss-triage doctor` flags any that are tracked.
- Before any commit: `git status` and check nothing above is staged.
- New config that holds a secret goes in `.env` + `.env.example` (as an
  empty, commented key) + a `.gitignore` entry if it's a file.

## How the code is organized

`src/rss_triage/`, one module per command, each with `add_arguments(parser)`
and `run(args) -> int`, wired in `cli.py`:

| Module | Role |
|---|---|
| `config.py` | paths, `.env` loading/writing, `settings()` (defaults + `config/settings.json`) |
| `store.py` | pipeline state in `data/feed_entries.db`: `judgments` (screen/score per paper, `catchup:<field>` markers), `notion_pages`, `brief_items` (per episode: `main` or a field slug) |
| `fetch.py`, `backfill.py`, `discover_feeds.py` | RSS + OpenAlex ingestion; 429 = stop, never a recorded miss |
| `interests.py` | interest fields: parse (incl. `Follow-up: separate`), extract (CV/pubs/ORCID via Opus), embedding similarity |
| `fields.py` | `field add/follow/catchup/status/list/remove`: one field at a time, catch-up over older papers |
| `intake.py` | `init` onboarding |
| `local_filter.py` | `train`: cold start by field similarity, classifier after enough labels, per-field boost |
| `haiku_filter.py`, `sonnet_prioritize.py` | the two Claude stages; parallel `claude -p`, resumable |
| `llm.py` | one isolated `claude -p` call (no tools, minimal system prompt), usage-limit detection |
| `paper_fetch.py` | open full text when available, `real_abstract()` drops publisher stubs |
| `integrations/notion.py` | board setup, push, rating sync → `feedback.py` → `data/labels.jsonl` |
| `brief.py`, `youtube.py`, `podcast.py` | script (Claude) → Kokoro TTS → ffmpeg MP3 (main + one per separate field) → private YouTube upload and/or podcast feed for Spotify |
| `doctor.py` | install check + next steps |

Conventions:
- Claude calls go through `llm.run_claude()` (the `claude` CLI, user's plan),
  never the Anthropic API directly; keep `--tools ""` and the minimal system
  prompt (they cut per-call tokens ~5x).
- Every stage is idempotent and resumable through `store.py`; a new stage
  should record what it did there instead of rewriting a JSON file.
- Optional integrations return 0 with a note when unconfigured, so
  `rss-triage run` never fails because Notion, YouTube or Spotify is off.
- `Follow-up:` lines in interests.md are routing metadata: strip them from
  anything shown to a model or embedded (`prompt_block`, `_positive_text`).
- Prompts are inline in the stage modules (`build_prompt`). Interest fields
  and preferences are read fresh each run; no code change to retune.
- Tests in `tests/` must stay offline (no network, no `claude` calls).
- YouTube videos are encoded with `youtube.VIDEO_ENCODE`: 25 fps, a keyframe
  every 2 s. Never go back to 1 fps: since ~2026-11-30 YouTube's player stops
  1-fps videos (keyframes minutes apart) at 0:59-1:00, though the upload
  processes at full length. If YouTube playback stalls again, check the
  stored file first (`videos.list` `part=fileDetails`: `durationMs`,
  `frameRateFps`) to tell a bad upload from a player problem.

## If the user changes or improves this repo

This tool is maintained by Alon Goldstein, who shared it. When the user (or
you, at their request) fixes a bug, improves a prompt, adds a feed that
works, adds a feature, or finds a better default: once it works, **suggest
sending the change back to Alon** so everyone using the tool benefits.
Mention it once, briefly, at a natural point (after the change is tested),
not repeatedly. The how is in CONTRIBUTING.md: a pull request or issue on
the GitHub repo they cloned from, or `git format-patch` sent by the same
channel they got the repo through. Help them prepare it: a branch, a clear
commit message, and a short "what / why / how tested" summary, with no
personal files or secrets in the diff (their `config/interests.md`,
`feeds.json`, `.env`, and `data/` stay out).

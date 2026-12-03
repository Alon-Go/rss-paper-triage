# How to set up and use RSS Paper Triage

About 15 minutes for the core, plus ~10 minutes each for the optional
Notion board and YouTube playlist.

> **Using Claude Code?** Open this folder in Claude Code and type `/onboard`,
> or say "install this for me". Claude does every step it can (venv,
> packages, config, extracting your interest fields from your CV) and tells
> you exactly what only you can do (Notion token, Google sign-in). This file
> is the manual version of the same steps.

---

## 1. What you need

| Need | Why | Get it |
|---|---|---|
| Python 3.10+ | runs everything | python.org, or `winget install Python.Python.3.12` / `brew install python` |
| Claude Code, logged in | Haiku/Sonnet calls (uses your Claude plan, no API key) | https://code.claude.com, then run `claude` once and log in |
| ffmpeg | audio brief only | Windows `winget install Gyan.FFmpeg` · macOS `brew install ffmpeg` · Linux `sudo apt install ffmpeg` |
| Notion account | ranking board only | free plan works |
| Google account with a YouTube channel | playlist only | youtube.com → create a channel |

## 2. Install

```bash
git clone <this repo URL> rss-paper-triage
cd rss-paper-triage
python -m venv .venv

# Windows
.venv\Scripts\python -m pip install -e ".[audio]"
# macOS / Linux
.venv/bin/python -m pip install -e ".[audio]"

cp .env.example .env        # Windows: copy .env.example .env
```

Activate the venv (`.venv\Scripts\activate` or `source .venv/bin/activate`)
so `rss-triage` is on your PATH, or call `.venv/Scripts/rss-triage` directly.
Drop `[audio]` if you don't want the audio brief.

Open `.env` and set `OPENALEX_CONTACT_EMAIL` to your email (it identifies you
to the free OpenAlex API; it is not a secret). Optional: a free key from
https://openalex.org/settings/api as `OPENALEX_API_KEY`, so abstract lookups
don't share a small budget with everyone on your network.

## 3. Onboarding

```bash
rss-triage init
```

1. **Feeds.** Pick from ~57 bundled journals and arXiv categories (psychology,
   HCI, cognitive science, decision science), and/or add your own RSS URLs.
   Most journals have a table-of-contents RSS link on their homepage; for
   arXiv use `https://rss.arxiv.org/rss/<category>`.
2. **Interest fields.** Choose one way:
   - type them yourself, or
   - extract from your **CV** (PDF/DOCX/TXT), or
   - extract from your **publication list** (.bib, text, PDF, DOCX), or
   - extract from your **ORCID iD** (reads your works from OpenAlex).

   Extraction uses Claude Sonnet; you see the result before it is saved.
   The same can be done later with
   `rss-triage interests --from-cv cv.pdf` (or `--from-pubs`, `--orcid`,
   `--manual`, and `--append` to add instead of replace).
3. **Preferences (optional).** Five short questions on what makes a paper a
   must-read for you (methods, near-misses). Skippable.

Then **edit `config/interests.md`**. Each field looks like:

```markdown
## Human trust in AI
How people calibrate trust in, and reliance on, advice from AI systems.
Include: trust calibration; automation bias; reliance on AI recommendations
Exclude: adversarial robustness with no human participants
```

The `Exclude:` line matters most: it names topics that share vocabulary with
the field but aren't what you want.

## 4. First run

```bash
rss-triage doctor      # fix anything marked !!
rss-triage run --no-brief --limit 20     # a small first pass to see the results
```

Look at `data/reports/prioritized.json` (Sonnet's scores) and
`data/reports/scored_papers.md` (the local model's picks). If the picks are
off, sharpen `config/interests.md` and run again; nothing is re-screened
unless it is new.

**Usage note:** a full daily run makes one Haiku call per forwarded paper
(up to `max_surfaced`, default 150) and one Sonnet call per paper that
passes. With a big feed list that is a noticeable share of a Pro plan's
5-hour window: lower `pipeline.max_surfaced` in `config/settings.json`, or
run overnight.

## 5. Ranking board in Notion (optional, recommended)

Your ratings are what teach the free local model your taste.

1. Go to https://www.notion.so/profile/integrations → **New integration** →
   type *Internal*, any name (e.g. "Paper Triage"), your workspace → Save →
   copy the **Internal Integration Secret**.
2. Put it in `.env`: `NOTION_TOKEN=ntn_...`
3. In Notion, create or open the page that should hold the board → `•••`
   menu (top right) → **Connections** → add your integration.
4. Copy that page's link (`•••` → Copy link), then:
   ```bash
   rss-triage notion-setup --parent "<the link>"
   ```
   This creates the **Paper Ranking** database and saves its id in `.env`.
5. In Notion, add the views it suggests (the API can't create views):
   - **To rate**: filter *My Rating is empty*, sort *Score* descending.
     A *Gallery* layout with Abstract shown works well on a phone.
   - **Ranked**: sort by *My Rating*, then *Score*.
   - one view per field: filter *Fields contains …*

Every run adds papers Sonnet scored ≥ 0.8 and reads your **My Rating**
choices back into `data/labels.jsonl`. After ~20 ratings (both "Interesting"
and "Not relevant") the local model switches from interest-similarity to a
trained classifier. The pipeline never edits *My Rating*, *Read*, or any
column you add.

No Notion? Rate in the terminal with `rss-triage scope`.

## 6. Morning audio brief (optional)

```bash
rss-triage tts-setup     # downloads the Kokoro voice model (~340 MB, once)
rss-triage brief         # builds today's episode
```

The brief covers the top 5 papers Sonnet scored ≥ 1.0 in the last week that
haven't been in a brief yet: question, design, sample, main result with
numbers, main limit, and why it matters for your fields. Output:
`data/briefs/YYYY-MM-DD/brief-YYYY-MM-DD.mp3` (with chapters), plus the
script. Knobs in `config/settings.json` → `brief` (number of papers, min
score, voices, `listener_name`, `script_model`: `opus` writes better prose and
uses more of your plan).

## 7. Private YouTube playlist (optional)

Lets you play the brief from the YouTube app on your phone. Uploads are
**private** (only you can see them).

1. https://console.cloud.google.com → create a project (any name).
2. **APIs & Services → Library** → enable **YouTube Data API v3**.
3. **APIs & Services → OAuth consent screen**: User type *External*; fill the
   app name and your email; on *Test users* add your own Google account.
   Then press **Publish app** (status *In production*). If you skip this,
   Google expires your sign-in after 7 days and uploads stop. You'll see an
   "unverified app" warning when signing in; that's expected for a personal
   app: *Advanced → Go to (app name)*.
4. **Credentials → Create credentials → OAuth client ID** → *Desktop app* →
   **Download JSON**.
5. ```bash
   rss-triage youtube-auth --client-secret path/to/client_secret_XXXX.json
   ```
   A browser opens; sign in with the account that owns the channel. This
   saves the tokens to `.env`, creates the private **Research Briefs**
   playlist, and turns YouTube publishing on. **Delete the JSON file
   afterwards** (it's gitignored, but there's no reason to keep it).
6. `rss-triage youtube-check` to confirm.

## 8. Run it every morning

**Windows** (PowerShell, from the repo folder):

```powershell
.\scripts\schedule_windows.ps1 -At 05:30
```

**macOS / Linux** (`crontab -e`):

```
30 5 * * * /path/to/rss-paper-triage/scripts/run_pipeline.sh
```

Both write to `logs/run.log`. The PC must be on (Windows wakes it from
sleep). Pick a time an hour or two before you want to listen; arXiv posts
new papers on weekday evenings US Eastern.

## 9. Tuning

All in `config/settings.json` (copy from `config/settings.example.json`;
only keys you set override the defaults):

| Key | Default | Meaning |
|---|---|---|
| `pipeline.window_days` | 14 | only papers fetched in the last N days are screened |
| `pipeline.max_surfaced` | 150 | papers the local model forwards to Haiku per run |
| `pipeline.per_field_boost` | 8 | closest papers per field always forwarded |
| `pipeline.field_floor` | 0.35 | minimum similarity for that (raise if a field pulls noise) |
| `pipeline.min_labels_for_classifier` | 20 | ratings needed before the classifier takes over |
| `notion.push_min_score` | 0.8 | Sonnet score needed to reach the board |
| `brief.papers` / `brief.min_score` | 5 / 1.0 | brief size and floor |
| `youtube.privacy` | private | or `unlisted` |

## 10. Troubleshooting

| Symptom | Fix |
|---|---|
| `claude CLI not on PATH` | install Claude Code, open a new terminal, run `claude` once |
| "Hit Claude's usage limit" | progress is saved; the next run continues where it stopped |
| Many "no abstract" papers | add `OPENALEX_API_KEY`; run `rss-triage backfill abstracts --days 14` |
| A feed shows `[error]` | `rss-triage discover-feeds "Journal name"`; some publishers block bots (marked `verified: false`) |
| YouTube `invalid_grant` | the OAuth app is in *Testing*: publish it (step 7.3), then `youtube-auth` again |
| Notion 404 / "can't see that page" | the page isn't shared with the integration (step 5.3) |
| Everything is "cut" by Haiku | fields too narrow or `Exclude` too broad; check `rss-triage interests --show` |

`rss-triage doctor` checks all of the above in one go (`--online` also tests
the Notion and YouTube credentials).

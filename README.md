# RSS Paper Triage

Every morning: the new papers in your field, filtered to the few that match
your research interests, ranked, and read to you as a short audio brief.

```
journal + arXiv RSS feeds
   │  fetch (+ free OpenAlex abstracts)
   ▼
local model ─────────── free, on your machine: relevant / irrelevant
   │                    (starts from your interest fields; learns from your ratings)
   ▼
Claude Haiku ────────── cheap screen: worth a closer look?
   ▼
Claude Sonnet ───────── score 0.00–2.00 + which of your fields it fits
   ▼
Notion ranking board ── you rate papers (Must read / Interesting / Not relevant);
   │                    ratings flow back and retrain the local model
   ▼
morning audio brief ─── top papers as a ~10-minute episode (local TTS),
                        optionally on a private YouTube playlist or Spotify
                        (+ its own episode for any field you follow separately)
```

- **Onboarding from your own work.** Interest fields are typed by hand or
  extracted by Claude Opus from your CV, a publication list (BibTeX/text/PDF),
  or your ORCID. Add a single field later with a catch-up over older papers,
  and follow any field up separately (own episode, own report).
- **Cheap by design.** Each stage only sees what the cheaper stage before it
  let through. Claude calls run through your Claude Code login (no API key).
- **Works on day one.** No labels needed: the local model ranks by similarity
  to your interest fields until you have rated ~20 papers.
- **Everything optional beyond the core.** No Notion? Rate in the terminal.
  No audio? You still get ranked lists. No YouTube? The MP3 is on disk.

**Fresh computer, only Claude Code installed?** Open Claude Code in your
home folder (or any folder you keep projects in) and paste:

> Download the repository https://github.com/Alon-Go/rss-paper-triage into a
> folder called rss-paper-triage here (install git first if it's missing,
> and help me sign in to GitHub if it asks). Then tell me how to open
> Claude Code in that folder.

Then open Claude Code **in the new `rss-paper-triage` folder** and type
`/onboard`. It goes phase by phase: tools (Python, ffmpeg), you and your
research area, interest fields (from your CV, publications or ORCID), a
first test run, the Notion board, the audio brief and where to listen
(YouTube or Spotify), and the daily schedule. You answer a few questions per
phase and do the clicks it can't (Notion token, Google/Spotify sign-in).

**Setup:** see [HOWTO.md](HOWTO.md). With Claude Code, open this folder and
type `/onboard` (or just ask "install this for me").

## Daily use

```bash
rss-triage run          # the whole chain; optional stages skip themselves if not set up
rss-triage doctor       # what's working, what's missing, what to do next
```

| Command | What it does |
|---|---|
| `init` | onboarding: feeds, interest fields, preferences |
| `interests --from-cv cv.pdf` / `--from-pubs pubs.bib` / `--orcid ID` / `--manual` / `--show` | create or update interest fields |
| `fetch` | pull new papers |
| `train` | local model picks papers for the screen |
| `filter-haiku` / `prioritize-sonnet` | the two Claude stages |
| `notion-setup --parent <page>` / `notion-push` / `sync-ratings` | the ranking board |
| `scope` | rate papers in the terminal instead of Notion |
| `brief` / `tts-setup` | the audio brief and its voice model |
| `field add "<name>" --draft "..." [--separate]` | add one field + catch-up on older papers |
| `field list` / `field status "<name>"` / `field follow "<name>" --separate\|--main` | follow a field up on its own |
| `youtube-auth` / `youtube-check` | private YouTube playlist |
| `podcast-setup` / `podcast-publish` | Spotify, via a podcast feed (public) |
| `backfill abstracts` | fill missing abstracts from OpenAlex |
| `digest-opus` | optional written digest of the top papers |

## Layout

```
config/    *.example.* templates (tracked); your feeds.json, interests.md,
           preferences.md, settings.json (gitignored)
data/      SQLite db, labels, reports, briefs (gitignored)
models/    Kokoro voice model (gitignored, `rss-triage tts-setup`)
src/rss_triage/   the CLI and every stage
scripts/   run_pipeline.bat/.sh + schedule_windows.ps1 for daily runs
tests/     offline tests: pip install -e ".[dev]" && pytest
docs/      design notes (PRD)
```

Secrets live only in `.env` (gitignored). `rss-triage doctor` warns if a
secret or personal file is ever tracked by git.

## Improving it

Changed a prompt, fixed a feed, made something better? Please send it back:
see [CONTRIBUTING.md](CONTRIBUTING.md).

MIT license.

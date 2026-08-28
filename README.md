# RSS Paper Triage

Turn a pile of journal RSS feeds into a weekly, preference-tuned reading
digest — without reading every table of contents yourself.

A free local classifier does the bulk elimination; a cheap-to-expensive
Claude funnel (Haiku → Sonnet → Opus) spends real money only on papers that
already survived everything free. The end product isn't a re-sorted list —
it's a written digest, grouped by theme, explaining *why* each paper matches
your stated interests.

See [`PRD.md`](PRD.md) for the full design rationale, including this
project's explicitly-named weakest points.

## The pipeline

```
Stage 0  init               — one-time setup: pick feeds, write your preferences
Stage 1  scope               — free — interactive labeling, bootstraps the local filter
Stage 2  train                — free/local — embeddings + logistic regression, tuned for recall
Stage 3  filter-haiku         — cheap  — coarse LLM cut before real money is spent
Stage 4  prioritize-sonnet    — mid    — the real ranking signal, float score 0.00-2.00
Stage 5  digest-opus          — higher — ONE call synthesizes the top N into a written digest
```

Every stage after extraction is strictly more expensive per item than the one
before it, and shrinks the set the next stage has to look at. If a stage is
skipped (e.g. no `claude` CLI installed), everything up to Stage 2 still
works standalone — `data/reports/scored_papers.md` is a usable ranked list
on its own.

## Requirements

- Python 3.10+
- The [`claude` CLI](https://code.claude.com/) installed and logged in
  (`claude auth login`) — only needed for Stages 3-5. This project shells out
  to it rather than calling the Anthropic API directly, so there's no
  `ANTHROPIC_API_KEY` to manage.
- Nothing else. No paid API keys, no required external services. OpenAlex
  (used for free enrichment) is free and keyless.

## Setup

```bash
git clone <this repo>
cd rss-paper-triage
python -m venv .venv

# Windows
.venv\Scripts\python -m pip install -e .
# macOS/Linux
.venv/bin/python -m pip install -e .

cp .env.example .env   # optional — fill in OPENALEX_CONTACT_EMAIL
```

Then, with the venv active (or prefix every command with
`.venv/bin/rss-triage` / `.venv\Scripts\rss-triage.exe`):

```bash
rss-triage init
```

This walks you through picking feeds (from a bundled starter list of ~50
verified psych/HCI/decision-science journals, or your own) and writes
`config/preferences.md` via a structured interview. Both files are yours —
gitignored, editable by hand any time.

## Day-to-day usage

```bash
rss-triage fetch --digest       # pull new entries from your feeds
rss-triage scope --n 25          # label 25 papers (bootstraps the filter — do this early and often at first)
rss-triage train                 # fit the local filter, writes data/reports/surfaced.json
rss-triage filter-haiku          # cheap LLM cut
rss-triage prioritize-sonnet     # real ranking, writes data/reports/prioritized.json
rss-triage digest-opus           # writes data/digests/YYYY-MM-DD.md
```

Or run the automated part of the chain (everything after Stage 1, which
stays manual on purpose — it needs a human) in one go:

```bash
rss-triage run                        # fetch -> train -> filter-haiku -> prioritize-sonnet -> digest-opus
rss-triage run --digest-n 10          # smaller digest
```

`scripts/run_pipeline.bat` (Windows) / `scripts/run_pipeline.sh`
(macOS/Linux) wrap that same chain for a scheduled task (Task Scheduler,
cron, launchd) — they don't need the venv activated first.

### Improving the filter over time

`rss-triage scope` bootstraps `data/labels.jsonl`, but the loop that actually
makes Stage 2 better over time is `rss-triage feedback`:

```bash
rss-triage feedback corrections.json
```

where `corrections.json` is `[{"link": "...", "revised_rank": 1.5}, ...]` —
hand-write this after reading a digest and disagreeing with something, or
export it from the optional Notion plugin below. `train`'s report also lists
the most *uncertain* unlabeled papers — labeling those (via `scope
--journal ...` or by hand-appending to `labels.jsonl`) improves the filter
fastest per label spent.

### Repairing feeds

Publisher RSS URLs occasionally change. `rss-triage discover-feeds` re-checks
and repairs `config/feeds.json`:

```bash
rss-triage discover-feeds                    # re-check everything already configured
rss-triage discover-feeds "Nature" "PNAS"     # just these
rss-triage discover-feeds --add "New Journal" 1234-5678
```

### Backfilling older entries

`fetch` only re-visits whatever window a feed currently shows. Entries that
scrolled out of that window, or were stored before enrichment existed, need:

```bash
rss-triage backfill enrich       # topics/keywords/abstract via stored link/entry_id
rss-triage backfill abstracts    # abstract-only, wider coverage (DOI or title search)
```

## Comparing models

Every LLM stage takes `--model` and reports per-item token usage, so you can
run the same batch through two models and compare before trusting a cheaper
one in the funnel:

```bash
rss-triage prioritize-sonnet --model haiku --in haiku_filtered.json --out compare_haiku.json
rss-triage prioritize-sonnet --model sonnet --in haiku_filtered.json --out compare_sonnet.json
```

## Optional: Notion plugin

Off by default — everything above works with zero external services. If you
want a phone-friendly "rate next" review surface, create a Notion database
yourself (schema in [`src/rss_triage/integrations/notion.py`](src/rss_triage/integrations/notion.py)'s
docstring), set `NOTION_TOKEN`/`NOTION_DATA_SOURCE_ID` in `.env`, then:

```bash
rss-triage export --in prioritized.json --sort-by sonnet_score --n 50 --notion-format --out for_notion.json
rss-triage notion-push --in for_notion.json
# ... rate papers in Notion by hand, filling in "Revised Rank" ...
rss-triage notion-pull-feedback --out notion_corrections.json
rss-triage feedback data/reports/notion_corrections.json
```

## Project layout

```
config/          feeds.json + preferences.md (yours, gitignored) and their .example templates
data/             feed_entries.db, labels.jsonl, data/reports/*.json, data/digests/*.md — all gitignored
src/rss_triage/   the CLI and every pipeline stage
scripts/          run_pipeline.bat / .sh — scheduler-friendly wrappers around `rss-triage run`
```

## License

MIT — see [`LICENSE`](LICENSE).

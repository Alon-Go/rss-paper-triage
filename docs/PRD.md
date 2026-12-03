# PRD — RSS Paper Triage

> **Status (v0.2):** this is the original v1 design. The shipped pipeline differs: interest fields
> (`config/interests.md`, extractable from a CV / publications / ORCID) drive a cold-start local model;
> the daily chain is local model -> Haiku screen -> Sonnet score -> Notion ranking board -> morning audio
> brief (Kokoro TTS) -> private YouTube playlist, with per-paper state in `store.py`. The Opus digest is an
> optional extra (`digest-opus`). See README.md and CLAUDE.md for the current design.


## Problem

Academic journal RSS/Atom feeds produce far more volume than any one reader can
triage by hand — this project's own seed list of ~50 psych/HCI/decision-science
journals produces hundreds of new entries a month. Reading title+abstract for
all of them doesn't scale; reading none of them means missing the few papers
that actually matter to a specific research interest. The goal is a pipeline
that turns "everything published in my field" into "the handful of papers
worth my actual attention this week," at a cost (in dollars and reading time)
that scales with how *promising* a paper looks, not with how much volume the
feeds produce.

## Non-goals

- Not a general-purpose research-paper search engine. It only sees what's in
  the RSS feeds you configure.
- Not a replacement for reading the paper. The end product is a triage digest
  and a ranked list, not a substitute for primary reading.
- Not trying to beat a human at judging relevance from full text. The whole
  design is a cost funnel: cheap/free stages do the bulk elimination, and the
  expensive stage (a frontier model reading real text) is reserved for the
  small set that already survived everything cheaper.

## Users

One person (or a small team sharing one preference profile) who reads the same
handful of journals regularly and wants a recurring, low-effort shortlist
instead of visiting 50 journal homepages. Assumes comfort running a CLI and
editing a markdown file to describe their own interests — this is a personal
research tool, not a hosted SaaS product.

## Design principle: a cost funnel, not a single filter

Every stage after extraction is strictly more expensive per item than the one
before it, and every stage's job is to shrink the set the next stage has to
look at:

```
extraction (feeds)  →  free, unlimited volume
       │
scope (human labels)  →  free, human time only, ~25-50 items/session
       │
local filter (Stage 2)  →  free/local compute, runs on 100% of unlabeled volume
       │  (tuned for recall — cheap to be wrong by over-including)
haiku filter (Stage 3)  →  cheap LLM call, runs on the local filter's output
       │  (coarse yes/no, cuts volume before real money is spent)
sonnet prioritizer (Stage 4)  →  mid-cost LLM call, float score 0.00-2.00
       │  (this is the real ranking signal)
opus digest (Stage 5)  →  expensive LLM call, runs ONCE on the top N only
       →  a written digest, not just a re-sorted list
```

If a stage is skipped (e.g. no `claude` CLI installed), the pipeline still
works end-to-end down to whatever stage is available — Stage 2's
`scored_papers.md` is itself a usable ranked list on its own.

## Pipeline stages

### Stage 0 — Intake (`rss-triage init`)

One-time interactive setup, run once per person/profile:

1. **Feed selection.** Offers the bundled example list
   (`config/feeds.example.json`, ~50 verified psych/HCI/decision-science
   journal feeds) to pick from, plus the option to add arbitrary RSS/Atom
   URLs. Writes `config/feeds.json` (gitignored — this is the user's own
   list, not shipped source).
2. **Preferences.** A structured interview (not a blank text box) —
   "what makes a paper a 2 (must-read)? a 0 (skip)? give a concrete example of
   each" — because a free-text prompt without prompts of its own tends to
   produce either nothing usable or generic boilerplate ("interesting AI
   research"). Writes `config/preferences.md` in the same free-text format
   Stage 4's prompt reads directly (no parsing) — see `config/preferences.example.md`.
   Editable by hand at any time after intake; no code change needed to
   retune criteria.

**Requirement:** intake must be resumable/re-runnable — re-running `init`
should offer to keep or replace an existing `feeds.json`/`preferences.md`
rather than silently overwriting hand-edited work.

### Stage 1 — Scope (`rss-triage scope`)

Before Stage 2 has any labels to train on, there is no model — only a guess.
Scope is the bootstrap: an interactive terminal labeler (title, journal,
authors, abstract when the feed has one) that asks for a 3-way judgment
(not interesting / interesting / highly relevant) against the
just-written `preferences.md`. This is explicitly framed as *ranking
preferences based on guesses* — early labels are the user testing whether
their stated preferences (Stage 0) actually match their in-the-moment
judgment, and disagreements are signal to go back and edit
`preferences.md`, not just training data.

**Requirement:** every label is durable immediately (appended to
`labels.jsonl` on each answer, not batched) — an interrupted session loses
nothing. Re-running picks up wherever labeling left off.

**Weakest point:** cold-start scope sessions are labeling against a title +
abstract only, no full text — the same weak signal Stage 2 will later use for
everything. If the user's early guesses are inconsistent (plausible — the
preferences are also new), the resulting labels teach Stage 2 to be
inconsistent too. Mitigate by treating the first ~30 labels as disposable and
expecting to revise them once real Stage 4/5 output starts disagreeing with
the reader's actual reaction.

### Stage 2 — Local filter (`rss-triage train`)

Fits a classifier on the labels from Stage 1 and scores every unlabeled entry.
Deliberately the cheapest possible thing that could work:

- Text = title + feed-supplied abstract (when present).
- Frozen sentence embeddings (`all-MiniLM-L6-v2`, local, CPU, ~80MB,
  downloaded once) — not fine-tuned. A logistic regression head is fit on top
  of the frozen embeddings.
- Optimized for **recall**, not precision: the classifier's job is only to
  shrink the set Stage 3 has to look at, and a false negative here (a genuinely
  interesting paper silently dropped) is much worse than a false positive (one
  boring paper costing one cheap Haiku call). The surfaced set is whatever
  clears a cross-validation-calibrated probability threshold for a target
  recall (default 90%), not a fixed top-N.
- Reports the most *uncertain* unlabeled items — the best next things to label
  in the next Scope session, since resolving those teaches the classifier the
  most per label spent.

**Requirement:** must degrade gracefully with very few labels — should say so
explicitly (e.g. "flagging 63% of everything because there isn't enough signal
yet") rather than silently produce a bad threshold and claim confidence.

**Naming note:** this PRD calls Stage 2 fitting a classifier on frozen
embeddings a "fine-tune" loosely, matching how the original ask for this
project described it. It is *not* fine-tuning the embedding model's weights —
see "Weakest point" below.

**Weakest point:** "fine-tune the small model" could reasonably mean actually
fine-tuning `all-MiniLM-L6-v2`'s weights on the labeled set (a real,
GPU-preferring training loop), not fitting a linear head on frozen embeddings.
This PRD deliberately chose the linear-head version: it runs on a laptop CPU
in seconds, needs no GPU dependency, and is trivially explainable/debuggable.
The cost is a real one — a linear head can't reshape the embedding space
itself, so if two papers are close in embedding space but the user's
preferences split them apart, Stage 2 structurally cannot learn to separate
them no matter how many labels it gets. If that turns out to matter in
practice (a real fine-tune measurably outperforms the linear head on held-out
labels), swapping in `sentence-transformers`' own fine-tuning API is a
contained change — Stage 2 is the only place `all-MiniLM-L6-v2` is used.

### Stage 3 — Haiku filter (`rss-triage filter-haiku`)

Runs on Stage 2's full surfaced set (which is deliberately loose — recall-
optimized, meaning it still contains a lot of noise). One isolated `claude -p
--model haiku` call per candidate: coarse binary judgment (relevant / not,
plus a one-line reason) against `preferences.md`. Cheap enough to run on
every surfaced item without a budget conversation; its only job is cutting
volume before Stage 4's heavier per-item cost.

**Requirement:** must be genuinely cheap per call — reuses the token-overhead
fixes already proven in this codebase's ancestor pipeline (`--tools ""`,
`--strict-mcp-config`, a minimal `--system-prompt`, prompt via stdin never CLI
arg) rather than re-deriving them.

### Stage 4 — Sonnet prioritizer (`rss-triage prioritize-sonnet`)

Runs on Stage 3's output. One isolated `claude -p --model sonnet` call per
candidate, same preferences file, same paper text (full-text fetch attempted
first, abstract fallback), scores 0.00-2.00 as a continuous scale (not three
buckets) with a one-sentence rationale. This is the real ranking signal the
rest of the pipeline exists to produce cheaply enough to reach.

**Requirement:** model must be swappable per stage without code changes (the
ancestor pipeline already proved this is worth having — running Haiku and
Sonnet side-by-side over the same items was the actual mechanism used to
validate that a cheaper model's judgments correlate well enough with a more
expensive one's before trusting it in the funnel). Keep that comparison
capability rather than hardcoding one model per stage.

### Stage 5 — Opus digest writer (`rss-triage digest-opus`)

The pipeline's actual deliverable. Takes the top N (default 20) from Stage 4
by score, fetches full text where possible, and makes **one** `claude -p
--model opus` call that writes a synthesized markdown digest — not a
re-sorted link list (Stages 2-4 already produce those as intermediate
artifacts). The digest groups papers by theme, gives each a short
plain-language summary tied to *why* it matches the reader's stated
preferences (quoting/paraphrasing `preferences.md`, not generic praise), and
calls out cross-paper connections when the batch has them (e.g. two papers
converging on the same finding from different methods).

**Requirement:** one call for the whole batch, not N calls — the synthesis
(seeing all N papers together) is the point; N separate summaries would just
be Stage 4's rationales restated at higher cost. Must cap total input size
(same `MAX_PAPER_TEXT_CHARS`-style truncation per paper the ancestor pipeline
used) so a batch of 20 full-text papers doesn't blow past context/cost limits
silently.

**Weakest point:** a single call synthesizing 20 papers' worth of text is the
most expensive, least-parallelizable, least-retryable step in the pipeline —
a failure partway (timeout, usage limit) currently means re-running the whole
digest from scratch, unlike Stages 3/4 which checkpoint per-item. Acceptable
for v1 given N is small and infrequent (weekly digest, not per-entry), but the
first thing to revisit if usage-limit interruptions turn out to hit this stage
often in practice.

## Feedback loop

`rss-triage feedback <file.json>` folds corrections (from re-reading the
digest, from the optional Notion plugin's "Revised Rank" column, or from any
JSON export shaped `{"link": ..., "revised_rank": <0-2>}`) back into
`labels.jsonl`, bucketed on the same 0-2 scale Stage 4 scores on. This is what
makes Stage 2 actually improve over time instead of being permanently
calibrated on the ~30-50 Stage 1 cold-start labels. Not part of the automated
`run` chain — always a deliberate, human-triggered step.

## Data model (local, gitignored)

- `data/feed_entries.db` — SQLite, one `entries` row per (journal, entry_id).
  Extraction fields (title, link, authors, published, summary) always
  present; enrichment fields (doi, topics, keywords, abstract) populated
  best-effort via OpenAlex.
- `data/labels.jsonl` — append-only, one JSON object per human label,
  keyed on (journal, entry_id).
- `data/reports/*.json` — the JSON handoff between stages (surfaced →
  haiku-filtered → prioritized), mirroring the file-handoff pattern the
  ancestor pipeline already used between `export_candidates.py` and
  `push_to_notion.py`, so any stage can be re-run standalone against a
  saved intermediate file without re-running everything upstream of it.
- `data/digests/YYYY-MM-DD.md` — Stage 5 output.

## Configuration & secrets

`.env` (gitignored, `.env.example` tracked): `OPENALEX_CONTACT_EMAIL`
(optional but recommended — OpenAlex's polite pool), plus the optional Notion
plugin's `NOTION_TOKEN`/`NOTION_DATA_SOURCE_ID`. Stages 3-5 need the `claude`
CLI installed and authenticated (`claude auth login`) — this project shells
out to it rather than calling the Anthropic API directly, matching the
ancestor pipeline's approach, so there is no `ANTHROPIC_API_KEY` handling to
get wrong.

## Optional: Notion plugin

Kept generic (no hardcoded database ID, no personal schema assumptions) and
off by default. Exists because a phone-friendly "rate next" review surface is
genuinely useful for the Scope/feedback loop, but the pipeline must be fully
usable with zero external services — local markdown/SQLite is the default and
primary path, not a fallback.

## Explicit weakest point of the overall design

The whole funnel assumes each stage's cheap judgment correlates well enough
with the next stage's expensive one that cutting volume early doesn't
silently discard papers a human would have flagged. That assumption is
checkable (run Haiku and Sonnet on the same batch and compare, as the
ancestor pipeline's model-comparison mode did) but is **not** verified by
construction — a badly-tuned Stage 2 recall target or an under-specified
`preferences.md` can quietly narrow the funnel too early, before Stage 4 or 5
ever sees the paper that got dropped. Mitigation is procedural, not
architectural: periodically raise `--target-recall`, check Stage 2's
"uncertain" list, and watch whether Stage 5 digests start feeling
suspiciously homogeneous (a sign the funnel narrowed too aggressively
upstream).

## Out of scope for v1

- Scheduling (Task Scheduler / cron wiring) — `rss-triage run` chains the
  stages; wiring it to a recurring trigger is left to the user's own OS, same
  as the ancestor pipeline's `run_pipeline.bat`.
- A hosted/multi-user version, auth, or a web UI.
- Actually fine-tuning the embedding model's weights (see Stage 2's weakest
  point) — the linear-head approach is the v1 choice, not a stopgap.

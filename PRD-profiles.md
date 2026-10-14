# PRD — Multi-User Profiles for RSS Paper Triage

Extends [`PRD.md`](PRD.md). That document explicitly scoped out "a hosted/
multi-user version" for v1 — this is not that. This is "one operator (Alon)
runs the same shared feed corpus through several people's separate
preference profiles," not auth, not a web UI, not self-service signup.

## Problem

The existing pipeline hardcodes one global `config/preferences.md`, one
`config/feeds.json`, one `data/labels.jsonl`, one classifier, one digest
stream — all derived from fixed paths in `config.py`. Alon wants to generate
a separate, preference-tuned digest for other readers (colleagues,
collaborators) without cloning the repo per person or hand-writing each
one's `preferences.md` from scratch. Two things are needed: (1) a data model
that keeps N readers' labels/classifiers/digests apart while sharing one
fetched-feeds corpus, and (2) a way to seed a new reader's preferences from
their actual publication record instead of an interview only they could
answer.

## Non-goals

- Not a hosted product — no auth, no per-user login, no web UI. Alon adds
  and runs profiles from the CLI, same trust model as the rest of this repo.
- Not scraping or profiling people who haven't asked for this. A profile is
  created because Alon wants to send *that specific person* a digest — not a
  general "look up anyone" tool. The auto-research step (below) is a
  convenience for onboarding someone Alon already has in mind, not a way to
  generate interest profiles of arbitrary third parties.
- Not re-deriving Stages 1-5 of the core pipeline — a profile is a
  parallel set of config/data files read by the *same* stage code
  (`scope`, `train`, `filter-haiku`, `prioritize-sonnet`, `digest-opus`),
  not a fork of the logic.
- Not solving feed-selection per profile in v1 — all profiles read from one
  shared `feeds.json`/`feed_entries.db` (one fetch job, not N). A profile
  narrowing to a journal subset is a plausible v2 ask, not in scope here.

## Users

Alon, running this from one checkout, managing a handful of profiles (his
own + a few colleagues/collaborators he wants to keep in the loop on a
subset of the same journal corpus). Still a personal/small-group tool, not
multi-tenant infrastructure.

## Design: shared corpus, per-profile everything else

```
config/feeds.json, data/feed_entries.db     ← ONE, shared across all profiles
       │
       ├── profiles/alon/         preferences.md, labels.jsonl, classifier state,
       │                          data/reports/*.json, data/digests/*.md
       ├── profiles/<colleague>/  (same shape)
       └── profiles/<colleague2>/ (same shape)
```

One fetch pulls new entries once; every profile's Stage 2-5 run scores that
same pool of entries against its own `preferences.md` and its own
`labels.jsonl`. This avoids N redundant fetch/enrich passes over the same
journals — the expensive-per-item stages (Haiku/Sonnet/Opus) are the only
thing that actually needs to run per profile, which is also where the
per-profile preference signal lives.

**Requirement — path resolution.** `config.py` currently derives `FEEDS_PATH`,
`PREFERENCES_PATH`, `DB_PATH`, `LABELS_PATH`, etc. as module-level constants
computed once from `REPO_ROOT`. That has to become a function of a
`--profile <name>` argument (default profile name, e.g. `default` or the
existing single-user layout, so today's single-user setups keep working
unmigrated). Every stage's CLI entry point needs `--profile` threaded
through; `config.FEEDS_PATH`/`DB_PATH` stay shared (no `--profile` prefix),
everything else in `config.py`'s path list moves under
`profiles/<name>/...`.

**Weakest point:** this is a real refactor of `config.py`'s "compute paths
once at import time" pattern into "resolve paths per invocation," touching
every stage module that currently imports `config.PREFERENCES_PATH` etc.
directly. Get this wrong and a stage silently reads/writes the wrong
profile's files — the failure mode is quiet (no error, just cross-profile
data mixing), not loud. Mitigate with a startup assertion that prints which
profile is active on every command, and by keeping today's unmigrated
single-profile layout as the literal default profile rather than requiring
a one-time migration script.

## Stage 0′ — Auto-onboarding a new profile (`rss-triage init-profile <name>`)

Replaces the blank-slate preferences interview for a *specific, named
person* with a research step, because a new reader added this way already
has a public record of what they actually work on — that's a stronger
starting signal than asking them to write a preferences doc from scratch
(and Alon is often onboarding someone *on their behalf*, not with them in
the room).

1. **Look them up.** Search for the person's name (plus any disambiguating
   context Alon supplies — institution, field) to find their publication
   record: Google Scholar profile, ORCID, department page, or a recent
   paper's author list as a starting point.
2. **Extract, don't summarize from memory.** From what's found, pull:
   their own papers (title + venue + year, last ~5-10 years weighted toward
   recent), their stated research topics/keywords where available, their
   frequent co-authors, and — where visible (a recent paper's reference
   list or a Scholar "cited by" page) — who they cite most, i.e. the
   intellectual neighborhood, not just their own output.
3. **Draft `preferences.md` from that, not from a template guess.** Turn the
   extracted material into the same structured shape Stage 0's interview
   produces (Core lenses / must-read territory / moderately-relevant
   territory / not-relevant territory) — but grounded in *their* actual
   papers as the concrete examples the template asks for, e.g. "must-read:
   work extending <their own 2024 paper's specific method>," not a generic
   restatement of their field name.
4. **Human review before first run.** Write the draft to
   `profiles/<name>/preferences.md` and print it for Alon to read and edit
   — never auto-approve a profile straight into scoring. This is the same
   "editable by hand, intake is a starting point not a locked answer"
   principle Stage 0 already uses, just applied to an interview Alon is
   conducting on the subject's behalf instead of the subject conducting it
   themselves.

**Requirement:** the research step must cite where each claim came from
(which paper, which profile page) inline in an intermediate scratch file
(`profiles/<name>/research-notes.md`, kept alongside `preferences.md`) —
not just a clean final preferences doc with no paper trail — so Alon can
spot-check "why does this think they care about X" before trusting the
profile's early digests.

**Weakest point:** a publication record answers "what has this person
worked on," which is a proxy for, not the same as, "what do they want to
read *now*." Someone's most-cited paper from 2015 says less about their
current interest than a throwaway line in a 2026 talk abstract would — but
the pipeline has no access to the latter. This is the same cold-start
problem Stage 1 already names (early labels are guesses to be revised), just
with a *better-informed* guess as the starting point. Mitigate the same way:
treat the auto-drafted `preferences.md` as disposable-and-revisable, and
weight the first real `scope`/`feedback` cycle heavily once the person has
actually reacted to a few digests.

**Also weak:** the auto-research step depends on web search actually
finding a disambiguated, correct person (common-name collisions, no online
presence, a different person who publishes under a similar name). No
citation-count/co-author heuristic protects against confidently profiling
the wrong person. Requirement: if the lookup is ambiguous (multiple
plausible matches), stop and ask Alon to disambiguate rather than guessing
and silently building a wrong profile.

## Per-profile run semantics (cold start vs. warm)

A brand-new profile has zero labels, so Stage 2's classifier (which needs
labeled examples to fit) has nothing to train on yet — Stage 2 is *skipped*,
not run-with-defaults, until a profile crosses a minimum label count (same
"< 30 labels" floor `local_filter.py` already checks for the single-profile
case).

**Cold-start candidate selection** (replaces Stage 2 for a profile with no/
too-few labels): take the newest `min(50, entries from the last 30 days)`
entries from the shared `feed_entries.db` that this profile hasn't already
scored — "leading 50 papers since last run, or the past month, whichever is
fewer" — as the volume-limiting step Stage 2 would otherwise provide. This
keeps a cold-start profile's first Haiku pass bounded in cost the same way
Stage 2's recall filter bounds a warm profile's, just using recency instead
of a trained classifier.

```
cold-start profile:
  shared entries  →  recency window (≤50, ≤30 days)  →  Stage 3 (Haiku, no
  context beyond the prompt+preferences.md)  →  Stage 4 (Sonnet ranks by
  importance)  →  Stage 5 (Opus digest)

warm profile (≥30 labels):
  shared entries  →  Stage 2 (trained local filter)  →  Stage 3 → 4 → 5
                                                          (unchanged from PRD.md)
```

Once a profile accumulates ≥30 labels (via `scope` sessions or `feedback`
folded back from read digests), its runs switch to the warm path
automatically — same threshold `local_filter.py` uses today, just evaluated
per-profile instead of globally.

**Requirement:** "since last run" needs a per-profile watermark (last
processed entry timestamp or id, stored in
`profiles/<name>/state.json`) so re-running doesn't re-score entries
already digested for that person, and so the 50-item cap is "50 new since
last time," not "50 total, forever."

## Data model additions

- `profiles/<name>/preferences.md` — same format/consumer as today's
  `config/preferences.md`, just profile-scoped.
- `profiles/<name>/research-notes.md` — auto-onboarding's sourced draft
  material (Stage 0′ output), kept for auditability, not read by any
  scoring prompt.
- `profiles/<name>/labels.jsonl`, `profiles/<name>/data/reports/*.json`,
  `profiles/<name>/data/digests/*.md` — same shapes as today's `data/`
  tree, profile-scoped.
- `profiles/<name>/state.json` — new: last-processed watermark + whether
  the profile is cold-start or warm (label count vs. the 30-label
  threshold), so `run --profile <name>` doesn't need to recompute that on
  every invocation.

## Out of scope for this PRD

- Per-profile feed subsets (all profiles share one `feeds.json`/`fetch` for
  now — see Non-goals).
- Automated re-onboarding (re-running Stage 0′ later to refresh a stale
  profile from an updated publication record) — a manual `init-profile
  <name> --refresh` is a plausible v2, not designed here.
- Any notion of the *subject* of a profile interacting with the system
  directly (rating their own digest, editing their own preferences.md) —
  today that's still Alon's job on their behalf, same trust boundary as
  everything else in this repo.

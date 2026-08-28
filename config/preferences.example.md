# Paper-scoring preferences (template)

This file is read as plain text into every Haiku/Sonnet/Opus prompt in the
pipeline (Stages 3-5) — no code change needed to retune it, just edit and
re-run. `rss-triage init` generates a real `preferences.md` from an
interactive interview; this file just documents the shape it produces, and is
a reasonable starting point to hand-edit instead.

Be concrete. "I like papers about AI" scores nothing usefully — a scoring
model needs to know what makes a paper a 2 versus a 0, ideally with an
example of each, or every score converges toward the same vague middle.

## Core lenses

Describe the 1-3 angles you actually read through — the thing you're really
asking of every paper, not the surface topic. Example shape:

- Lens 1: <what question does this paper have to answer, for you, to matter>
- Lens 2: <...>

## Score 1.5-2.0 (must-read) territory

List concrete subtopics/methods/populations that land here. Be specific
enough that two different papers sharing only a keyword (not the actual
subject) don't both qualify. Example:

- <topic A>, especially when combined with <method/context>
- <topic B> studied via <rigorous methodology you actually trust>

## Score ~1.0 (moderately relevant) territory

Adjacent work that's worth surfacing but isn't centrally what you're after —
useful for calibrating the boundary, since most disagreements happen here,
not at the extremes.

## Score 0 (not relevant) territory

Be explicit about near-misses — the "sounds relevant but isn't" case is what
actually needs the strongest signal, since it's where shared vocabulary
without shared subject matter shows up:

- <topic that shares vocabulary with your interest but isn't actually about it>
- <adjacent field that's out of scope even though it overlaps superficially>

## Notes for the scoring model

- Use the full 0.00-2.00 range as a continuous scale, not three buckets.
- Weigh actual subject matter over surface vocabulary overlap.

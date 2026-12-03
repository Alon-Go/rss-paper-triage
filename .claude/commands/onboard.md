---
description: Install and set up RSS Paper Triage (venv, interest fields from your CV or publications, Notion board, audio brief, YouTube or Spotify)
---

Set up RSS Paper Triage for me, following the "When the user asks to install
/ set up" playbook in CLAUDE.md.

- Start by running the environment checks (Python, ffmpeg, `claude`), then
  create the venv and install the package with the `audio` and `dev` extras.
- Ask me, in one message, for: the email to use for OpenAlex, my research
  area (to choose feeds), and how to build my interest fields (a CV path, a
  publication list path, an ORCID iD, or my own description).
- Ask whether I want the brief on YouTube (private), Spotify (public podcast
  feed), both, or just the MP3 on disk.
- Do every step you can yourself. For each step only I can do (Notion
  integration token, Google Cloud OAuth client, signing in, scheduling),
  tell me exactly what to click, then wait for me.
- Run `rss-triage doctor` after each stage and end with its result: what
  works, what is optional, and the single next thing I should do.
- Never print or commit secrets; never commit my personal config.

$ARGUMENTS

---
description: Install and set up RSS Paper Triage step by step (tools, interest fields from your CV or publications, Notion board, audio brief, YouTube or Spotify)
---

Set up RSS Paper Triage for me, following the "When the user asks to install
/ set up" playbook in CLAUDE.md. Go in this order, ONE phase at a time: ask
only that phase's questions, wait for my answers, do the work, tell me in one
or two lines what is done, then move on.

1. **Tools.** Check Python ≥ 3.10, git and ffmpeg. For anything missing, tell
   me what it is for and the one command that installs it (Windows `winget`,
   macOS `brew`, Linux `apt`); run it after I agree. If a fresh install isn't
   found yet, use its full path or tell me to restart Claude Code here and
   type `/onboard` again. Then create the venv, install the package with the
   `audio` and `dev` extras, and run `pytest`.
2. **About me.** Ask for the email to use for OpenAlex (only sent to
   OpenAlex, never public) and my research area in a sentence. Pick feeds
   from `config/feeds.example.json` (+ arXiv categories) and show me the list
   to confirm.
3. **Interest fields.** Ask how to build them: a CV path, a publication list
   path, an ORCID iD, or my own description. Extract them (Opus, a few
   minutes), show them, adjust until I confirm. Ask whether any field should
   be followed up separately (its own episode).
4. **First run.** Fetch, then run the pipeline without the brief on ~20
   papers; show what ranked highest and ask whether it matches my taste.
5. **Ranking board.** Ask: Notion (recommended) or rating in the terminal.
   For Notion, walk me through the integration token and page sharing click
   by click, then create the board.
6. **Audio.** Download the voice model, build one brief, then ask where I
   want to listen: YouTube (private), Spotify (a PUBLIC podcast feed: say so
   before I choose), both, or just the MP3 on disk. Walk me through the
   steps only I can do, click by click.
7. **Schedule.** Ask what time the brief should be ready; register the daily
   run after I confirm.
8. **Wrap up.** Run `rss-triage doctor`; tell me what works, what is still
   optional, and the single next thing to do. Offer (don't just do it) to add
   the short note to my global `~/.claude/CLAUDE.md`.

I can say "skip" to any phase. Never print or commit secrets, never commit my
personal config; if I paste a secret into the chat, write it to `.env` and
don't repeat it.

$ARGUMENTS

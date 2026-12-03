# Sending improvements back

This tool was shared by Alon Goldstein, who keeps improving it. If you fix
something, improve a prompt, find feeds that work for your field, or build a
feature, please send it back so the next person (and you, on the next
update) gets it.

## What's worth sending

- Bug fixes, and errors you hit even if you didn't fix them (an issue is fine).
- Better prompts (in `haiku_filter.py`, `sonnet_prioritize.py`, `brief.py`,
  `interests.py`) with a sentence on what got better.
- New verified feeds for `config/feeds.example.json` (journals or arXiv
  categories other researchers in your field would want).
- Better defaults in `config.py` → `DEFAULT_SETTINGS`.
- New optional integrations (another TTS engine, podcast feed, Zotero, ...).

## What never goes in a contribution

Your `.env`, `config/feeds.json`, `config/interests.md`,
`config/preferences.md`, `config/settings.json`, anything in `data/`,
`models/`, `logs/`, your CV, OAuth JSON files. They are gitignored; check
`git status` before committing anyway. `rss-triage doctor` warns if one is
tracked.

## How

**With access to the GitHub repo you cloned from:**

```bash
git checkout -b my-improvement
# make the change, then:
pytest                      # offline tests must pass
git add <the files you changed>
git commit -m "Short description of what and why"
git push -u origin my-improvement
```

Then open a pull request describing **what** changed, **why**, and **how you
tested it** (e.g. "ran `rss-triage run --limit 20` for 3 days; Sonnet now
skips commentaries").

**Without access:** make the commits locally as above, then

```bash
git format-patch origin/main -o my-patches
```

and send the `my-patches` folder (zip it) to Alon through whatever channel
you got this repo from, with the same what / why / how-tested note.

If you use Claude Code, ask it to "prepare my changes to send back"; it
knows this process (see CLAUDE.md).

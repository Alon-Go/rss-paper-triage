"""Offline tests: no network, no `claude` calls, no model downloads.

Run:  pip install -e ".[dev]"  then  pytest
"""
from __future__ import annotations

import argparse
import hashlib
import json

import numpy as np
import pytest

from rss_triage import brief, config, interests, local_filter, store
from rss_triage.integrations import notion


def fake_embed(texts):
    """Deterministic bag-of-words hashing embedder (stands in for MiniLM)."""
    out = []
    for t in texts:
        v = np.zeros(64, dtype=np.float32)
        for w in t.lower().replace(".", " ").replace(";", " ").split():
            v[int(hashlib.md5(w.encode()).hexdigest(), 16) % 64] += 1
        out.append(v)
    return np.array(out).reshape(len(out), 64)


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    cfg = tmp_path / "config"
    data = tmp_path / "data"
    cfg.mkdir()
    for name, value in {
        "CONFIG_DIR": cfg, "DATA_DIR": data, "REPORTS_DIR": data / "reports", "DIGESTS_DIR": data / "digests",
        "BRIEFS_DIR": data / "briefs", "DB_PATH": data / "feed_entries.db", "LABELS_PATH": data / "labels.jsonl",
        "INTERESTS_PATH": cfg / "interests.md", "PREFERENCES_PATH": cfg / "preferences.md",
        "SETTINGS_PATH": cfg / "settings.json", "FEEDS_PATH": cfg / "feeds.json", "ENV_PATH": tmp_path / ".env",
    }.items():
        monkeypatch.setattr(config, name, value)
    monkeypatch.setattr(local_filter, "embed_texts", fake_embed)
    config.ensure_data_dirs()
    return tmp_path


FIELDS = [
    {"name": "Trust in AI", "description": "How people trust AI advice.",
     "include": ["trust calibration", "reliance on AI advice"], "exclude": ["adversarial robustness"]},
    {"name": "Sleep", "description": "Sleep and circadian rhythms.", "include": ["insomnia", "circadian rhythm"], "exclude": []},
]


def test_interests_roundtrip(workspace):
    interests.write_fields(FIELDS, assume_yes=True)
    assert interests.field_names() == ["Trust in AI", "Sleep"]
    parsed = interests.parse_body(*interests.load_fields()[0])
    assert parsed["include"] == ["trust calibration", "reliance on AI advice"]
    assert parsed["exclude"] == ["adversarial robustness"]
    assert interests.clean_tags(["trust in ai", "Unknown", "Sleep", "sleep"]) == ["Trust in AI", "Sleep"]
    # append keeps old fields and skips duplicates
    interests.write_fields([{"name": "sleep"}, {"name": "Memory"}], append=True, assume_yes=True)
    assert interests.field_names() == ["Trust in AI", "Sleep", "Memory"]


def test_field_similarity_prefers_matching_paper(workspace):
    interests.write_fields(FIELDS, assume_yes=True)
    papers = fake_embed(["insomnia and circadian rhythm in shift workers", "trust calibration with AI advice"])
    names, sim = interests.field_similarity(papers, fake_embed)
    assert names == ["Trust in AI", "Sleep"]
    assert sim[0, 1] > sim[0, 0] and sim[1, 0] > sim[1, 1]


def _add_entries(rows):
    conn = store.connect()
    for i, (title, abstract) in enumerate(rows):
        conn.execute("INSERT INTO entries (journal, feed_url, entry_id, title, link, authors, summary, abstract, fetched_at)"
                     " VALUES (?,?,?,?,?,?,?,?,?)", ("J", "u", f"e{i}", title, f"https://x/{i}", "A. Author", "", abstract,
                                                     store.now_iso()))
    conn.commit()
    return conn


def test_cold_start_local_model_and_store(workspace):
    interests.write_fields(FIELDS, assume_yes=True)
    config.save_settings({"pipeline": {"field_floor": 0.2, "per_field_boost": 1}})
    conn = _add_entries([
        ("Insomnia treatment trial", "circadian rhythm and insomnia in adults"),
        ("Trust calibration in AI advice", "reliance on AI advice in decisions"),
        ("Corrigendum", "fix"),
        ("Galaxy formation", "dark matter halos and star formation rates"),
    ])
    args = argparse.Namespace(target_recall=None, max_surfaced=None, uncertain=5, all_time=False)
    assert local_filter.run(args) == 0
    surfaced = json.loads((config.REPORTS_DIR / "surfaced.json").read_text())
    titles = {s["title"] for s in surfaced}
    assert "Insomnia treatment trial" in titles and "Trust calibration in AI advice" in titles
    assert "Corrigendum" not in titles and "Galaxy formation" not in titles

    # screened papers are not forwarded again
    for s in surfaced:
        store.record(conn, s["journal"], s["entry_id"], "screen", model="haiku", relevant=True, why="")
    assert local_filter.run(args) == 0
    assert all(s["title"] == "Galaxy formation" for s in json.loads((config.REPORTS_DIR / "surfaced.json").read_text()))

    # score + brief selection: highest first, never repeated
    store.record(conn, "J", "e0", "score", model="sonnet", score=1.6, why="w", fields=["Sleep"])
    store.record(conn, "J", "e1", "score", model="sonnet", score=1.2, why="w", fields=["Trust in AI"])
    picked = brief.select_papers(conn, 5, 1.0, 7)
    assert [p["entry_id"] for p in picked] == ["e0", "e1"] and picked[0]["fields"] == ["Sleep"]
    store.mark_briefed(conn, "J", "e0", "2026-01-01")
    assert [p["entry_id"] for p in brief.select_papers(conn, 5, 1.0, 7)] == ["e1"]
    conn.close()


def test_script_parse_and_validate():
    script = "[INTRO]\nGood morning. Two papers today.\n[ITEM]\n" + "word " * 100 + "\n[ITEM]\n" + "word " * 100 + "\n[OUTRO]\nBye."
    parts = brief.parse_script(script)
    assert [k for k, _ in parts] == ["INTRO", "ITEM", "ITEM", "OUTRO"]
    s = config.DEFAULT_SETTINGS["brief"]
    assert brief.validate(script, 2, s) == []
    assert any("ITEM" in p for p in brief.validate(script, 3, s))
    assert any("URL" in p for p in brief.validate(script + " see https://x.org", 2, s))


def test_real_abstract():
    from rss_triage.paper_fetch import real_abstract
    stub = ("<p>Publication date: April 2027</p><p><b>Source:</b> Computers in Human Behavior, Volume 189</p>"
            "<p>Author(s): Valerie Jones Taylor, Sandra Manfreda, Juan V. Valladares, Jared Cutler, Someone Else</p>")
    real = "<p>We ran a preregistered experiment with 1,200 participants. " + "Results showed effects. " * 10 + "</p>"
    assert real_abstract(stub) == ""
    assert real_abstract(stub, real).startswith("We ran a preregistered")
    assert real_abstract(None, "too short") == ""


def test_notion_helpers():
    pid = "409fd3dfc41580bead6ac84a1d8689cc"
    want = "409fd3df-c415-80be-ad6a-c84a1d8689cc"
    assert notion.page_id_from(f"https://www.notion.so/My-Page-{pid}?pvs=4") == want
    assert notion.page_id_from(want) == want
    assert notion.page_id_from(pid) == want
    props = notion.page_properties({"title": "T", "score": 1.234, "score_why": "w", "fields": ["Sleep"],
                                    "journal": "Nature, Inc", "authors": "A", "abstract": "x", "link": "https://x",
                                    "published": "Tue, 03 Dec 2026 10:00:00 GMT"})
    assert props["Score"]["number"] == 1.23 and props["Published"]["date"]["start"] == "2026-12-03"
    assert "," not in props["Journal"]["select"]["name"]


def test_set_env_var(workspace):
    config.ENV_PATH.write_text("# comment\n# NOTION_TOKEN=\nOTHER=1\n", encoding="utf-8")
    config.set_env_var("NOTION_TOKEN", "abc")
    config.set_env_var("NEW_KEY", "z")
    text = config.ENV_PATH.read_text()
    assert "NOTION_TOKEN=abc" in text and "OTHER=1" in text and "NEW_KEY=z" in text and "# NOTION_TOKEN" not in text


def test_cli_builds():
    from rss_triage import cli
    parser = cli.build_parser()
    for cmd in ["init", "interests --show", "doctor", "run --no-brief", "fetch", "train", "filter-haiku",
                "prioritize-sonnet", "notion-push", "sync-ratings", "brief --script-only", "tts-setup",
                "youtube-check", "scope", "notion-setup --parent x", "youtube-auth"]:
        parser.parse_args(cmd.split())


def _paper(conn, i, title, score, fields):
    conn.execute("INSERT INTO entries (journal, feed_url, entry_id, title, link, summary, fetched_at)"
                 " VALUES ('J', 'f', ?, ?, 'http://x', 'abstract text', ?)", (f"e{i}", title, store.now_iso()))
    store.record(conn, "J", f"e{i}", "score", model="sonnet", score=score, why="w", fields=fields)


def test_separate_field_followup_and_brief_selection(workspace):
    fields = [dict(f) for f in FIELDS]
    fields[1]["separate"] = True
    interests.save_fields(fields)
    assert "Follow-up: separate" in config.INTERESTS_PATH.read_text(encoding="utf-8")
    assert interests.separate_fields() == ["Sleep"]
    assert interests.find_field("sleep") == "Sleep"
    assert "Follow-up" not in interests.prompt_block()           # never shown to Haiku/Sonnet
    assert "Follow-up" not in interests._positive_text(interests.load_fields()[1][1])

    conn = store.connect()
    _paper(conn, 1, "Trust paper", 1.8, ["Trust in AI"])
    _paper(conn, 2, "Sleep paper", 1.9, ["Sleep"])
    _paper(conn, 3, "Both paper", 1.5, ["Trust in AI", "Sleep"])
    sep = interests.separate_fields()
    main = [p["title"] for p in brief.select_papers(conn, 5, 1.0, 7, separate=sep)]
    assert main == ["Trust paper", "Both paper"]                  # sleep-only paper stays out of the main brief
    own = [p["title"] for p in brief.select_papers(conn, 5, 1.0, 7, field="Sleep", separate=sep)]
    assert own == ["Sleep paper", "Both paper"]
    store.mark_briefed(conn, "J", "e2", "2026-01-01", brief.brief_key("Sleep"))
    assert [p["title"] for p in brief.select_papers(conn, 5, 1.0, 7, field="Sleep")] == ["Both paper"]
    assert store.last_brief_date(conn, "sleep") == "2026-01-01"
    assert store.briefed_keys(conn) == set()                      # main brief tracked separately
    conn.close()


def test_briefed_table_migrates(workspace):
    import sqlite3
    conn = store.connect()
    conn.execute("CREATE TABLE briefed (journal TEXT, entry_id TEXT, brief_date TEXT)")
    conn.execute("INSERT INTO briefed VALUES ('J', 'old', '2025-12-01')")
    conn.commit()
    conn.close()
    conn = store.connect()
    assert store.briefed_keys(conn) == {("J", "old")}
    assert not conn.execute("SELECT 1 FROM sqlite_master WHERE name='briefed'").fetchone()
    conn.close()


def test_podcast_feed_xml():
    from xml.etree import ElementTree as ET
    from rss_triage import podcast
    c = dict(config.DEFAULT_SETTINGS["spotify"], base_url="https://u.github.io/pod/", owner_email="a@b.org",
             title="Brief & <News>")
    xml = podcast.feed_xml(c, [{"guid": "g1", "file": "brief-2026-01-01.mp3", "title": "Ep 1 & more",
                                "description": "d", "bytes": 123, "seconds": 60,
                                "pub_date": "Thu, 01 Jan 2026 06:00:00 +0000"}])
    root = ET.fromstring(xml)                                     # well-formed despite & and <
    ch = root.find("channel")
    assert ch.find("title").text == "Brief & <News>"
    enc = ch.find("item/enclosure")
    assert enc.get("url") == "https://u.github.io/pod/episodes/brief-2026-01-01.mp3"
    assert enc.get("type") == "audio/mpeg" and enc.get("length") == "123"
    itunes = "{http://www.itunes.com/dtds/podcast-1.0.dtd}"
    assert ch.find(f"{itunes}image").get("href") == "https://u.github.io/pod/cover.jpg"
    assert ch.find(f"{itunes}owner/{itunes}email").text == "a@b.org"


def test_extraction_uses_opus():
    import inspect
    assert interests.EXTRACT_MODEL == "opus"
    assert inspect.signature(interests.extract_fields).parameters["model"].default == "opus"


def test_youtube_render_not_1fps(workspace, monkeypatch, tmp_path):
    """1-fps uploads with minute-long GOPs stall in YouTube's player at 1:00 (2026-12)."""
    from rss_triage import youtube
    calls = []

    def fake_run(cmd, **kw):
        calls.append(cmd)
        return argparse.Namespace(stdout="702.0\n")
    monkeypatch.setattr(youtube.subprocess, "run", fake_run)
    youtube.render_mp4(tmp_path / "brief.mp3")
    ff = next(c for c in calls if c[0] == "ffmpeg")
    assert ff[ff.index("-r") + 1] == "25" and ff[ff.index("-g") + 1] == "50"

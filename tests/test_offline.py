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

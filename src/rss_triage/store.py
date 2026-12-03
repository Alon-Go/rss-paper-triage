"""Pipeline state in feed_entries.db: which papers each LLM stage already judged,
which were sent to Notion, and which were read out in a brief.

Without this, every daily run would re-screen the whole database. With it,
each stage only spends calls on papers it has never seen, and a run that was
cut off (usage limit, Ctrl-C) resumes for free.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS judgments (
    journal TEXT NOT NULL,
    entry_id TEXT NOT NULL,
    stage TEXT NOT NULL,          -- 'screen' (Haiku) or 'score' (Sonnet)
    model TEXT,
    relevant INTEGER,             -- screen: 1/0
    score REAL,                   -- score: 0.00-2.00
    why TEXT,
    fields TEXT,                  -- JSON list of interest-field names
    tokens INTEGER,
    judged_at TEXT NOT NULL,
    PRIMARY KEY (journal, entry_id, stage)
);
CREATE TABLE IF NOT EXISTS notion_pages (
    journal TEXT NOT NULL,
    entry_id TEXT NOT NULL,
    page_id TEXT,
    pushed_at TEXT NOT NULL,
    PRIMARY KEY (journal, entry_id)
);
CREATE TABLE IF NOT EXISTS brief_items (
    journal TEXT NOT NULL,
    entry_id TEXT NOT NULL,
    brief_key TEXT NOT NULL,      -- 'main', or the slug of a separately followed field
    brief_date TEXT NOT NULL,
    PRIMARY KEY (journal, entry_id, brief_key)
);
"""


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def days_ago_iso(days: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="seconds")


def connect() -> sqlite3.Connection:
    """Opens the db with every table present (entries via fetch.get_db)."""
    from .fetch import get_db
    conn = get_db(config.DB_PATH)
    conn.executescript(SCHEMA)
    # v0.2 kept one brief per paper in `briefed`; move those rows to the main brief
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='briefed'").fetchone():
        conn.execute("INSERT OR IGNORE INTO brief_items SELECT journal, entry_id, 'main', brief_date FROM briefed")
        conn.execute("DROP TABLE briefed")
        conn.commit()
    return conn


def judged_keys(conn: sqlite3.Connection, stage: str) -> set[tuple[str, str]]:
    return {(j, e) for j, e in conn.execute("SELECT journal, entry_id FROM judgments WHERE stage = ?", (stage,))}


def record(conn: sqlite3.Connection, journal: str, entry_id: str, stage: str, *, model: str,
           relevant: bool | None = None, score: float | None = None, why: str = "",
           fields: list[str] | None = None, tokens: int | None = None) -> None:
    conn.execute(
        """INSERT OR REPLACE INTO judgments
           (journal, entry_id, stage, model, relevant, score, why, fields, tokens, judged_at)
           VALUES (?,?,?,?,?,?,?,?,?,?)""",
        (journal, entry_id, stage, model, None if relevant is None else int(relevant), score, why,
         json.dumps(fields or [], ensure_ascii=False), tokens, now_iso()),
    )
    conn.commit()


def paper_rows(conn: sqlite3.Connection, where: str, params: tuple = ()) -> list[dict]:
    """Entries joined with their screen/score judgments, as dicts."""
    sql = f"""
        SELECT e.journal, e.entry_id, e.title, e.link, e.authors, e.published,
               COALESCE(NULLIF(e.abstract, ''), e.summary, '') AS abstract, e.doi,
               s.relevant AS screen_relevant, s.why AS screen_why,
               c.score AS score, c.why AS score_why, c.fields AS fields, c.model AS score_model,
               c.judged_at AS scored_at
        FROM entries e
        LEFT JOIN judgments s ON s.journal = e.journal AND s.entry_id = e.entry_id AND s.stage = 'screen'
        LEFT JOIN judgments c ON c.journal = e.journal AND c.entry_id = e.entry_id AND c.stage = 'score'
        WHERE {where}
    """
    cur = conn.execute(sql, params)
    cols = [d[0] for d in cur.description]
    out = []
    from .paper_fetch import real_abstract
    for row in cur.fetchall():
        rec = dict(zip(cols, row))
        rec["fields"] = json.loads(rec["fields"]) if rec.get("fields") else []
        rec["abstract"] = real_abstract(rec.get("abstract"))
        out.append(rec)
    return out


def mark_notion(conn, journal, entry_id, page_id):
    conn.execute("INSERT OR REPLACE INTO notion_pages VALUES (?,?,?,?)", (journal, entry_id, page_id, now_iso()))
    conn.commit()


def notion_keys(conn) -> dict[tuple[str, str], str]:
    return {(j, e): p for j, e, p in conn.execute("SELECT journal, entry_id, page_id FROM notion_pages")}


def mark_briefed(conn, journal, entry_id, brief_date, brief_key: str = "main"):
    conn.execute("INSERT OR REPLACE INTO brief_items VALUES (?,?,?,?)", (journal, entry_id, brief_key, brief_date))
    conn.commit()


def briefed_keys(conn, brief_key: str = "main") -> set[tuple[str, str]]:
    return {(j, e) for j, e in conn.execute("SELECT journal, entry_id FROM brief_items WHERE brief_key = ?",
                                            (brief_key,))}


def last_brief_date(conn, brief_key: str) -> str | None:
    row = conn.execute("SELECT MAX(brief_date) FROM brief_items WHERE brief_key = ?", (brief_key,)).fetchone()
    return row[0] if row else None

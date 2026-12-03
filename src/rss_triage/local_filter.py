#!/usr/bin/env python3
"""Stage 2 — Local model: free relevant / irrelevant cut before any LLM call.

Runs on your machine (sentence embeddings, all-MiniLM-L6-v2, ~80 MB, CPU,
downloaded once). Picks which recent, not-yet-screened papers go on to the
Haiku screen. Two modes, chosen automatically:

- Cold start (fewer than `min_labels_for_classifier` labels, default 20):
  papers are ranked by embedding similarity to your interest fields in
  config/interests.md. No labels needed, so day one already works.
- Classifier (enough labels): a logistic-regression head on the frozen
  embeddings, trained on data/labels.jsonl (from `scope`, Notion ratings, or
  `feedback`). Tuned for RECALL: the cut-off is calibrated by cross-validation
  to keep `target_recall` (default 90%) of the papers you'd call interesting.
  A false positive costs one cheap Haiku call; a false negative loses a paper.

In both modes each interest field also forwards its closest
`per_field_boost` papers (above `field_floor` similarity), so a narrow field
is never crowded out by a broad one. The total is capped at `max_surfaced`.
All knobs live in config/settings.json ("pipeline").

Writes data/reports/surfaced.json (Haiku's input) and scored_papers.md
(human-readable, includes the most uncertain papers: label those next to
improve the model fastest).

Usage:
    rss-triage train
    rss-triage train --target-recall 0.95 --max 300
    rss-triage train --all-time        # ignore the window_days limit
"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
from collections import Counter

import numpy as np
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import classification_report, precision_recall_curve
from sklearn.model_selection import StratifiedKFold, cross_val_predict

from . import config, interests, store
from .paper_fetch import real_abstract

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

_embedder = None


def embed_texts(texts):
    """Encode texts with a cached local sentence-embedding model (free, no API key)."""
    global _embedder
    if _embedder is None:
        from sentence_transformers import SentenceTransformer
        _embedder = SentenceTransformer("all-MiniLM-L6-v2")
    texts = list(texts)
    if not texts:
        return np.zeros((0, 384), dtype=np.float32)
    return _embedder.encode(texts, show_progress_bar=False, batch_size=32)


LABEL_TO_INT = {"very_not_interesting": 0, "interesting": 1, "highly_relevant": 2}
INT_TO_LABEL = {v: k for k, v in LABEL_TO_INT.items()}

TAG_RE = re.compile(r"<[^>]+>")

# Non-paper filler that feeds include alongside real articles.
JUNK_TITLE_RE = re.compile(
    r"^(editorial board|advisory board|corrigendum|correction|erratum|retraction|table of contents|contents|"
    r"author index|subject index|acknowledg|reviewer|in memoriam|obituary|issue information|front matter)"
    r"|\band contents$",
    re.I,
)


def clean_html(text):
    if not text:
        return ""
    text = TAG_RE.sub(" ", text)
    return re.sub(r"\s+", " ", text).strip()


def load_entries(db_path=None, since: str | None = None):
    """{(journal, entry_id): {...}} for real papers (junk titles dropped).
    Text = title + the longer of (enriched abstract, feed summary)."""
    db_path = db_path or config.DB_PATH
    con = sqlite3.connect(db_path)
    sql = "SELECT journal, entry_id, title, link, authors, summary, abstract, fetched_at FROM entries"
    rows = con.execute(sql + (" WHERE fetched_at >= ?" if since else ""), (since,) if since else ()).fetchall()
    con.close()
    entries = {}
    for journal, entry_id, title, link, authors, summary, abstract, fetched_at in rows:
        if not title or JUNK_TITLE_RE.match(title.strip()):
            continue
        body = real_abstract(abstract, summary)
        entries[(journal, entry_id)] = {
            "journal": journal, "entry_id": entry_id, "title": title, "link": link,
            "authors": authors, "text": f"{title}. {body}", "fetched_at": fetched_at,
        }
    return entries


def load_labels(labels_path=None):
    """Latest label per paper wins (feedback appends corrections)."""
    labels_path = labels_path or config.LABELS_PATH
    labels = {}
    if labels_path.exists():
        with labels_path.open("r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    rec = json.loads(line)
                    labels[(rec["journal"], rec["entry_id"])] = rec["label"]
    return labels


def build_classifier():
    return LogisticRegression(max_iter=2000, class_weight="balanced")


def pick_recall_threshold(y_binary, p_positive, target_recall):
    """Highest probability threshold whose recall >= target_recall."""
    precision, recall, thresholds = precision_recall_curve(y_binary, p_positive)
    precision, recall = precision[:-1], recall[:-1]
    ok = recall >= target_recall
    if not ok.any():
        return 0.0, recall.min() if len(recall) else 0.0, precision[0] if len(precision) else 0.0
    candidate_idx = np.where(ok)[0]
    best_idx = candidate_idx[np.argmax(thresholds[candidate_idx])]
    return thresholds[best_idx], recall[best_idx], precision[best_idx]


def train_classifier(entries_all, labels, target_recall):
    """Fit on every labeled paper we still have text for.
    Returns (clf, threshold, report_lines); clf is None when there is too little to learn from."""
    keys = [k for k in labels if k in entries_all]
    y = [LABEL_TO_INT[labels[k]] for k in keys]
    counts = Counter(y)
    lines = [f"Training on {len(keys)} labels: " + ", ".join(f"{INT_TO_LABEL[c]}={n}" for c, n in sorted(counts.items()))]
    if len(counts) < 2 or min(counts.values()) < 2:
        lines.append("Need at least 2 labels in each of two classes; staying in cold-start mode.")
        return None, None, lines
    X = embed_texts(entries_all[k]["text"] for k in keys)
    y_binary = np.array([0 if v == 0 else 1 for v in y])
    threshold = None
    try:
        n_splits = max(2, min(5, min(counts.values())))
        cv = StratifiedKFold(n_splits=n_splits, shuffle=True, random_state=0)
        y_pred = cross_val_predict(build_classifier(), X, y, cv=cv)
        lines.append(f"Cross-validated ({n_splits}-fold; noisy with few labels):\n" +
                     classification_report(y, y_pred, target_names=[INT_TO_LABEL[i] for i in sorted(set(y))],
                                           zero_division=0))
        if 0 in counts and len(set(y_binary)) == 2:
            proba_cv = cross_val_predict(build_classifier(), X, y, cv=cv, method="predict_proba")
            p_pos = 1 - proba_cv[:, sorted(set(y)).index(0)]
            threshold, rec, prec = pick_recall_threshold(y_binary, p_pos, target_recall)
            frac = (p_pos >= threshold).mean()
            lines.append(f"Recall calibration: threshold={threshold:.3f} cv_recall={rec:.2f} "
                         f"cv_precision={prec:.2f}, would forward {frac:.0%} of papers.")
            if frac > 0.5:
                lines.append("Weak filter so far (forwards over half). Label the 'uncertain' papers to tighten it.")
    except ValueError as e:
        lines.append(f"Skipped cross-validation ({e}).")
    clf = build_classifier().fit(X, y)
    return clf, threshold, lines


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--target-recall", type=float, default=None, help="override settings pipeline.target_recall")
    parser.add_argument("--max", dest="max_surfaced", type=int, default=None, help="override settings pipeline.max_surfaced")
    parser.add_argument("--uncertain", type=int, default=20, help="how many most-uncertain papers to list")
    parser.add_argument("--all-time", action="store_true", help="consider every stored paper, not only the last window_days")


def run(args: argparse.Namespace) -> int:
    config.ensure_data_dirs()
    s = config.settings()["pipeline"]
    target_recall = args.target_recall or s["target_recall"]
    max_surfaced = args.max_surfaced or s["max_surfaced"]
    report_path = config.REPORTS_DIR / "scored_papers.md"
    surfaced_path = config.REPORTS_DIR / "surfaced.json"

    if not config.DB_PATH.exists():
        print("No papers yet. Run `rss-triage fetch` first.")
        return 1
    conn = store.connect()
    already = store.judged_keys(conn, "screen")
    conn.close()

    entries_all = load_entries()
    labels = load_labels()
    since = None if args.all_time else store.days_ago_iso(s["window_days"])
    window = load_entries(since=since) if since else entries_all
    cand_keys = [k for k in window if k not in labels and k not in already]
    fields = interests.load_fields()
    print(f"{len(window)} papers in the window, {len(cand_keys)} not yet labeled or screened. "
          f"{len(labels)} labels, {len(fields)} interest fields.")
    if not cand_keys:
        surfaced_path.write_text("[]", encoding="utf-8")
        print("Nothing new to screen. (Run `rss-triage fetch` for new papers.)")
        return 0

    report = ["# Local model results\n"]
    clf, threshold = None, None
    if len(labels) >= s["min_labels_for_classifier"]:
        clf, threshold, lines = train_classifier(entries_all, labels, target_recall)
        report += lines
        print("\n".join(lines))
    if clf is None:
        if not fields:
            print("No interest fields and not enough labels to train. Run `rss-triage interests` "
                  "(or `rss-triage scope` to label papers) first.")
            return 1
        print(f"Cold start ({len(labels)} labels): ranking by similarity to your interest fields.")
        report.append(f"Cold start ({len(labels)} labels): ranked by similarity to interest fields.")

    print(f"Embedding {len(cand_keys)} candidate papers (local, CPU)...")
    emb = embed_texts(window[k]["text"] for k in cand_keys)
    if fields:
        names, sim = interests.field_similarity(emb, embed_texts, fields)
    else:
        names, sim = [], np.zeros((len(cand_keys), 0))
    best_sim = sim.max(axis=1) if sim.shape[1] else np.zeros(len(cand_keys))

    if clf is not None:
        proba = clf.predict_proba(emb)
        ci = {c: i for i, c in enumerate(clf.classes_)}
        zeros = np.zeros(len(cand_keys))
        p_not = proba[:, ci[0]] if 0 in ci else zeros
        p_int = proba[:, ci[1]] if 1 in ci else zeros
        p_high = proba[:, ci[2]] if 2 in ci else zeros
        score = p_int + 2 * p_high
        uncertainty = 1 - proba.max(axis=1)
        passes = (1 - p_not) >= threshold if threshold is not None else np.ones(len(cand_keys), dtype=bool)
    else:
        floor = s["field_floor"]
        score = np.clip(best_sim, 0, 1) * 2      # similarity on the 0-2 display scale
        uncertainty = 1 - np.clip(np.abs(best_sim - floor) / max(floor, 1e-6), 0, 1)
        passes = best_sim >= floor

    chosen: dict[int, list[str]] = {}
    for i in np.argsort(-score):
        if len(chosen) >= max_surfaced:
            break
        if passes[i]:
            chosen[int(i)] = []
    # per-field boost: each field forwards its closest papers even when outranked
    for j, name in enumerate(names):
        taken, seen = 0, set()
        for i in np.argsort(-sim[:, j]):
            if taken >= s["per_field_boost"] or sim[i, j] < s["field_floor"]:
                break
            t = re.sub(r"\W+", " ", window[cand_keys[i]]["title"].lower()).strip()
            if t in seen:
                continue
            seen.add(t)
            chosen.setdefault(int(i), []).append(name)
            taken += 1

    def top_fields(i):
        return [names[j] for j in np.argsort(-sim[i])[:3] if sim[i, j] >= s["field_floor"]] if names else []

    surfaced = []
    for i in sorted(chosen, key=lambda i: -score[i]):
        e = window[cand_keys[i]]
        surfaced.append({
            "journal": e["journal"], "entry_id": e["entry_id"], "title": e["title"], "link": e["link"],
            "authors": e["authors"], "local_score": round(float(score[i]), 4),
            "uncertainty": round(float(uncertainty[i]), 4), "field_similarity": round(float(best_sim[i]), 4),
            "likely_fields": top_fields(i), "boosted_for": chosen[i],
        })
    surfaced_path.write_text(json.dumps(surfaced, indent=2, ensure_ascii=False), encoding="utf-8")

    report.append(f"\n## Forwarded to the Haiku screen: {len(surfaced)} of {len(cand_keys)} new papers\n")
    for r in surfaced:
        extra = f" (boost: {', '.join(r['boosted_for'])})" if r["boosted_for"] else ""
        report.append(f"- **[{r['local_score']:.2f}]** [{r['title']}]({r['link']}) — *{r['journal']}*{extra}")
    report.append(f"\n## {args.uncertain} most uncertain (label these next to improve the model fastest)\n")
    for i in np.argsort(-uncertainty)[: args.uncertain]:
        e = window[cand_keys[i]]
        report.append(f"- **[unc={uncertainty[i]:.2f}]** [{e['title']}]({e['link']}) — *{e['journal']}*")
    report_path.write_text("\n".join(report), encoding="utf-8")

    print(f"Forwarded {len(surfaced)} of {len(cand_keys)} papers -> {surfaced_path.name}  (report: {report_path.name})")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    add_arguments(parser)
    return run(parser.parse_args())


if __name__ == "__main__":
    raise SystemExit(main())

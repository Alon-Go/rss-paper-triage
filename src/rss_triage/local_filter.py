#!/usr/bin/env python3
"""Stage 2 — Local filter: fit the free step-1 interest classifier on
data/labels.jsonl and score every unlabeled entry.

Reads every hand-labeled paper (from Stage 1's labels.jsonl) and every RSS
entry (from feed_entries.db), embeds title+abstract text with a local
sentence-embedding model, fits a logistic regression classifier on the
embeddings, reports cross-validated performance, then scores all
still-unlabeled entries and writes a ranked report plus a JSON handoff file
for Stage 3.

This is a linear classifier head fit on FROZEN embeddings, not a fine-tune of
the embedding model's own weights — see PRD.md's Stage 2 "weakest point" for
why that's the deliberate v1 choice (CPU-only, no GPU dependency, trivially
explainable) and what it costs (a linear head can't reshape the embedding
space, so two preferences that are close in embedding space but split by the
reader's actual judgment are structurally unlearnable by this stage no matter
how many labels it gets).

Why embeddings, not TF-IDF: measured via compare_features.py -- embeddings
alone scored macro F1 0.560 vs. TF-IDF's 0.393 in the pipeline this project
grew out of (43% relative improvement), and beat TF-IDF+embeddings combined
too. Bag-of-words TF-IDF can't distinguish "AI in a restaurant-recommendation
marketing study" from "AI and human trust" -- both share the token "AI".
Embeddings capture that distinction. The embedding model (all-MiniLM-L6-v2,
~80MB, downloaded once and cached locally) runs on CPU and is still
free/local -- no API key, no per-call cost.

The model predicts P(very_not_interesting), P(interesting), P(highly_relevant)
per paper. Ranking score = P(interesting) + 2*P(highly_relevant), so a paper
the model is confident is "highly relevant" outranks one it's merely
confident is "interesting" -- collapsing to a binary target would throw that
distinction away.

Optimizing for recall, not precision: missing a genuinely interesting paper
(false negative) is worse than forwarding a boring one to Stage 3 (false
positive) -- Stage 3 just wastes one cheap Haiku call. So instead of a fixed
top-N cutoff, the "surfaced" list is calibrated from cross-validated
out-of-fold probabilities to hit --target-recall (default 0.9) on
interesting-or-above, and reports what fraction of papers that costs. Early
on, with few labels, hitting high recall may require flagging most papers --
that's the model telling you it doesn't have enough signal yet, not a bug.

Usage:
    rss-triage train                    # eval + recall-calibrated surface list + 20 most uncertain
    rss-triage train --target-recall 0.95
    rss-triage train --uncertain 40
"""
from __future__ import annotations

import argparse
import json
import re
import sys

import numpy as np
from sklearn.linear_model import LogisticRegression
from sklearn.model_selection import StratifiedKFold, cross_val_predict
from sklearn.metrics import classification_report, precision_recall_curve

from . import config

_embedder = None


def embed_texts(texts):
    """Encode texts with a cached local sentence-embedding model (free, no API key)."""
    global _embedder
    if _embedder is None:
        from sentence_transformers import SentenceTransformer
        _embedder = SentenceTransformer("all-MiniLM-L6-v2")
    return _embedder.encode(list(texts), show_progress_bar=False, batch_size=32)


if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

LABEL_TO_INT = {"very_not_interesting": 0, "interesting": 1, "highly_relevant": 2}
INT_TO_LABEL = {v: k for k, v in LABEL_TO_INT.items()}

TAG_RE = re.compile(r"<[^>]+>")

# Non-paper filler that RSS feeds include alongside real articles -- wastes
# labeling/reading effort if it reaches the model or a human reviewer.
JUNK_TITLE_RE = re.compile(
    r"^(editorial board|advisory board|corrigendum|erratum|table of contents|contents|"
    r"author index|subject index|acknowledg|reviewer|in memoriam|obituary)"
    r"|\band contents$",
    re.I,
)


def clean_html(text):
    if not text:
        return ""
    text = TAG_RE.sub(" ", text)
    return re.sub(r"\s+", " ", text).strip()


def load_entries(db_path=None):
    import sqlite3
    db_path = db_path or config.DB_PATH
    con = sqlite3.connect(db_path)
    cur = con.cursor()
    cur.execute("SELECT journal, entry_id, title, link, authors, summary FROM entries")
    rows = cur.fetchall()
    con.close()
    entries = {}
    for journal, entry_id, title, link, authors, summary in rows:
        if JUNK_TITLE_RE.match((title or "").strip()):
            continue
        text = (title or "") + ". " + clean_html(summary)
        entries[(journal, entry_id)] = {
            "journal": journal,
            "entry_id": entry_id,
            "title": title,
            "link": link,
            "authors": authors,
            "text": text,
        }
    return entries


def load_labels(labels_path=None):
    labels_path = labels_path or config.LABELS_PATH
    labels = {}
    if labels_path.exists():
        with labels_path.open("r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                rec = json.loads(line)
                labels[(rec["journal"], rec["entry_id"])] = rec["label"]
    return labels


def build_classifier():
    return LogisticRegression(max_iter=2000, class_weight="balanced")


def pick_recall_threshold(y_binary, p_positive, target_recall):
    """Lowest probability threshold whose recall >= target_recall (highest precision among ties)."""
    precision, recall, thresholds = precision_recall_curve(y_binary, p_positive)
    # precision_recall_curve returns arrays 1 longer than thresholds (last point is recall=0,precision=1 sentinel)
    precision, recall = precision[:-1], recall[:-1]
    ok = recall >= target_recall
    if not ok.any():
        return 0.0, recall.min() if len(recall) else 0.0, precision[0] if len(precision) else 0.0
    candidate_idx = np.where(ok)[0]
    best_idx = candidate_idx[np.argmax(thresholds[candidate_idx])]
    return thresholds[best_idx], recall[best_idx], precision[best_idx]


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--target-recall", type=float, default=0.9,
                         help="minimum fraction of true interesting/highly_relevant papers the surface list must catch (default 0.9)")
    parser.add_argument("--uncertain", type=int, default=20, help="how many most-uncertain unlabeled papers to report (good next-labeling targets)")


def run(args: argparse.Namespace) -> int:
    config.ensure_data_dirs()
    report_path = config.REPORTS_DIR / "scored_papers.md"
    surfaced_path = config.REPORTS_DIR / "surfaced.json"

    entries = load_entries()
    labels = load_labels()

    if len(labels) < 30:
        print(f"Only {len(labels)} labels so far -- results will be noisy. Keep running `rss-triage scope`.", file=sys.stderr)

    keys = [k for k in labels if k in entries]
    missing = [k for k in labels if k not in entries]
    if missing:
        print(f"Warning: {len(missing)} labeled papers not found in feed_entries.db (db rebuilt since labeling?)", file=sys.stderr)

    X_text = [entries[k]["text"] for k in keys]
    y = [LABEL_TO_INT[labels[k]] for k in keys]
    y_binary = np.array([0 if v == 0 else 1 for v in y])  # interesting or highly_relevant = positive

    from collections import Counter
    counts = Counter(y)
    print(f"Training on {len(keys)} labeled papers: " +
          ", ".join(f"{INT_TO_LABEL[c]}={n}" for c, n in sorted(counts.items())))

    print("Embedding labeled papers...")
    X_emb = embed_texts(X_text)

    n_splits = min(5, min(counts.values())) if counts and min(counts.values()) >= 2 else 2
    threshold, cv_recall, cv_precision, cv_frac_flagged = None, None, None, None
    try:
        cv = StratifiedKFold(n_splits=n_splits, shuffle=True, random_state=0)
        clf = build_classifier()
        y_pred = cross_val_predict(clf, X_emb, y, cv=cv)
        print(f"\n--- Cross-validated performance ({n_splits}-fold, n={len(keys)}) ---")
        print("(noisy with this few labels -- directional signal, not a real benchmark)")
        print(classification_report(y, y_pred, target_names=[INT_TO_LABEL[i] for i in sorted(set(y))], zero_division=0))

        proba_cv = cross_val_predict(clf, X_emb, y, cv=cv, method="predict_proba")
        class_index = {c: i for i, c in enumerate(sorted(set(y)))}
        p_positive_cv = 1 - proba_cv[:, class_index.get(0, 0)]
        threshold, cv_recall, cv_precision = pick_recall_threshold(y_binary, p_positive_cv, args.target_recall)
        cv_frac_flagged = (p_positive_cv >= threshold).mean()
        print(f"--- Recall calibration (target recall >= {args.target_recall:.0%}) ---")
        print(f"threshold={threshold:.3f}  cv_recall={cv_recall:.2f}  cv_precision={cv_precision:.2f}  "
              f"would flag {cv_frac_flagged:.0%} of papers")
        if cv_frac_flagged > 0.5:
            print("That's a weak filter (flagging over half of everything) -- more labels, "
                  "especially of the 'uncertain' list below, should tighten this.")
    except ValueError as e:
        print(f"Skipping cross-validation ({e}) -- need more labels per class.", file=sys.stderr)

    clf = build_classifier()
    clf.fit(X_emb, y)

    unlabeled_keys = [k for k in entries if k not in labels]
    unlabeled_text = [entries[k]["text"] for k in unlabeled_keys]
    print(f"Embedding {len(unlabeled_keys)} unlabeled papers...")
    unlabeled_emb = embed_texts(unlabeled_text)
    proba = clf.predict_proba(unlabeled_emb)
    class_index = {c: i for i, c in enumerate(clf.classes_)}

    scored = []
    for k, p in zip(unlabeled_keys, proba):
        p_very_not = p[class_index.get(0, -1)] if 0 in class_index else 0.0
        p_interesting = p[class_index.get(1, -1)] if 1 in class_index else 0.0
        p_highly = p[class_index.get(2, -1)] if 2 in class_index else 0.0
        p_positive = 1 - p_very_not
        score = p_interesting + 2 * p_highly
        uncertainty = 1 - max(p)  # 0 = confident, higher = uncertain
        scored.append((score, p_positive, uncertainty, k))

    scored.sort(key=lambda t: -t[0])

    if threshold is not None:
        surfaced = [s for s in scored if s[1] >= threshold]
    else:
        surfaced = scored  # no calibration possible yet -- surface everything, ranked

    by_uncertainty = sorted(scored, key=lambda t: -t[2])
    uncertain = by_uncertainty[: args.uncertain]

    lines = ["# Step-1 filter results\n"]
    lines.append(f"Trained on {len(keys)} labels ({', '.join(f'{INT_TO_LABEL[c]}={n}' for c, n in sorted(counts.items()))}). "
                 f"Scoring {len(unlabeled_keys)} unlabeled papers.\n")
    if threshold is not None:
        lines.append(f"Surface threshold P(interesting-or-above) >= {threshold:.3f}, calibrated to "
                      f"cv_recall={cv_recall:.2f} (target {args.target_recall:.0%}), cv_precision={cv_precision:.2f}.\n")

    lines.append(f"\n## Surfaced for Stage 3: {len(surfaced)} of {len(unlabeled_keys)} unlabeled papers\n")
    for score, p_pos, unc, k in surfaced:
        e = entries[k]
        lines.append(f"- **[{score:.2f}]** [{e['title']}]({e['link']}) — *{e['journal']}*")

    lines.append(f"\n## {len(uncertain)} most uncertain (best next papers to label -- label these to improve the filter fastest)\n")
    for score, p_pos, unc, k in uncertain:
        e = entries[k]
        lines.append(f"- **[unc={unc:.2f}, score={score:.2f}]** [{e['title']}]({e['link']}) — *{e['journal']}*")

    report_path.write_text("\n".join(lines), encoding="utf-8")

    surfaced_out = []
    for score, p_pos, unc, k in surfaced:
        e = entries[k]
        surfaced_out.append({
            "journal": e["journal"], "entry_id": e["entry_id"], "title": e["title"],
            "link": e["link"], "authors": e["authors"], "local_score": round(float(score), 4),
            "uncertainty": round(float(unc), 4),
        })
    surfaced_path.write_text(json.dumps(surfaced_out, indent=2, ensure_ascii=False), encoding="utf-8")

    print(f"\nWrote {report_path}")
    print(f"Wrote {surfaced_path} ({len(surfaced_out)} candidates for `rss-triage filter-haiku`)")
    print(f"Surfaced {len(surfaced)} of {len(unlabeled_keys)} unlabeled papers for Stage 3.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    add_arguments(parser)
    return run(parser.parse_args())


if __name__ == "__main__":
    raise SystemExit(main())

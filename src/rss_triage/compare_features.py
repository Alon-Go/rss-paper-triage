#!/usr/bin/env python3
"""Dev tool: compare feature representations for Stage 2's classifier via
cross-validation.

TF-IDF is a bag-of-words model -- it can't tell "AI in a restaurant-
recommendation marketing study" from "AI and human trust" apart from shared
surface tokens like "AI". Sentence embeddings capture more of that semantic
distinction. This script fits the same downstream classifier on three feature
sets -- TF-IDF only, embeddings only, and both concatenated -- using the same
cross-validation setup local_filter.py uses, and reports which actually wins
on your own labeled set. Don't guess this; measure it. (Embeddings won this
comparison on the labeled set this project originally grew out of -- macro F1
0.560 vs. TF-IDF's 0.393 -- which is why local_filter.py defaults to
embeddings-only. Worth re-running here if you're deciding whether that choice
still holds for your own preferences/labels.)

Usage:
    rss-triage compare-features
"""
from __future__ import annotations

import sys
from collections import Counter

import numpy as np
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.linear_model import LogisticRegression
from sklearn.model_selection import StratifiedKFold, cross_val_predict
from sklearn.metrics import classification_report, f1_score
from scipy.sparse import hstack, csr_matrix

from .local_filter import load_entries, load_labels, LABEL_TO_INT, INT_TO_LABEL

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def get_embeddings(texts):
    from sentence_transformers import SentenceTransformer
    model = SentenceTransformer("all-MiniLM-L6-v2")
    return model.encode(texts, show_progress_bar=True, batch_size=32)


def evaluate(name, X, y, n_splits):
    cv = StratifiedKFold(n_splits=n_splits, shuffle=True, random_state=0)
    clf = LogisticRegression(max_iter=2000, class_weight="balanced")
    y_pred = cross_val_predict(clf, X, y, cv=cv)
    macro_f1 = f1_score(y, y_pred, average="macro")
    print(f"\n=== {name} (macro F1 = {macro_f1:.3f}) ===")
    print(classification_report(y, y_pred, target_names=[INT_TO_LABEL[i] for i in sorted(set(y))], zero_division=0))
    return macro_f1


def run(_args=None) -> int:
    entries = load_entries()
    labels = load_labels()
    keys = [k for k in labels if k in entries]
    texts = [entries[k]["text"] for k in keys]
    y = np.array([LABEL_TO_INT[labels[k]] for k in keys])

    if len(keys) < 10:
        print(f"Only {len(keys)} labels -- run `rss-triage scope` more before this comparison is meaningful.")
        return 1

    counts = Counter(y)
    print(f"n={len(keys)}: " + ", ".join(f"{INT_TO_LABEL[c]}={n}" for c, n in sorted(counts.items())))
    n_splits = min(5, min(counts.values())) if min(counts.values()) >= 2 else 2

    results = {}

    tfidf = TfidfVectorizer(ngram_range=(1, 2), max_features=5000, stop_words="english", min_df=2)
    X_tfidf = tfidf.fit_transform(texts)
    results["tfidf"] = evaluate("TF-IDF only", X_tfidf, y, n_splits)

    print("\nComputing sentence embeddings for all labeled papers...")
    X_emb = get_embeddings(texts)
    results["embeddings"] = evaluate("Sentence embeddings only (local_filter.py's default)", X_emb, y, n_splits)

    X_combined = hstack([X_tfidf, csr_matrix(X_emb)])
    results["combined"] = evaluate("TF-IDF + embeddings combined", X_combined, y, n_splits)

    print("\n--- Summary (macro F1, higher is better) ---")
    for name, score in sorted(results.items(), key=lambda t: -t[1]):
        print(f"  {name}: {score:.3f}")
    winner = max(results, key=results.get)
    print(f"\nWinner: {winner}")
    return 0


def add_arguments(parser) -> None:
    pass


def main() -> int:
    import argparse
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    return run(parser.parse_args())


if __name__ == "__main__":
    raise SystemExit(main())

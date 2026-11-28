"""All classification metrics are computed here, from per-report predictions only."""
from __future__ import annotations

import numpy as np
from scipy.stats import binomtest
from sklearn.metrics import (accuracy_score, cohen_kappa_score, confusion_matrix,
                             f1_score, precision_recall_fscore_support)

LABELS = [0, 1, 2, 3]


def wilson(k: int, n: int, z: float = 1.959964) -> tuple[float, float]:
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * np.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return float(c - h), float(c + h)


def summarize(y_true, y_pred, n_boot: int = 2000, seed: int = 42) -> dict:
    """y_pred may hold -1 for a failed/invalid output; it counts as an error."""
    y, p = np.asarray(y_true), np.asarray(y_pred)
    valid = p >= 0
    pp = np.where(valid, p, -1)
    cm = confusion_matrix(y, pp, labels=[-1] + LABELS)[1:, :]  # rows R0-3; col0 = failed
    correct = int((y == p).sum())
    prec, rec, f1, sup = precision_recall_fscore_support(y, pp, labels=LABELS, zero_division=0)
    kappa_input = np.where(valid, p, (y + 2) % 4)  # a failure is scored as a wrong class
    out = {
        "n": int(len(y)),
        "n_failed": int((~valid).sum()),
        "correct": correct,
        "accuracy": correct / len(y),
        "accuracy_wilson95": wilson(correct, len(y)),
        "macro_precision": float(prec.mean()),
        "macro_recall": float(rec.mean()),
        "macro_f1": float(f1.mean()),
        "weighted_f1": float(np.average(f1, weights=sup)),
        "kappa_quadratic": float(cohen_kappa_score(y, kappa_input, labels=LABELS, weights="quadratic")),
        "kappa_linear": float(cohen_kappa_score(y, kappa_input, labels=LABELS, weights="linear")),
        "kappa_unweighted": float(cohen_kappa_score(y, kappa_input, labels=LABELS)),
        "per_class": {f"R{k}": {"precision": float(prec[k]), "recall": float(rec[k]),
                                 "f1": float(f1[k]), "support": int(sup[k])} for k in LABELS},
        "confusion_matrix_failed_first": cm.tolist(),
        "under_triage": int(((p >= 0) & (p < y)).sum()),
        "over_triage": int(((p >= 0) & (p > y)).sum()),
        "non_adjacent_errors": int(((p >= 0) & (np.abs(p - y) >= 2)).sum()),
        "r3_missed_as_r0_r1": int(((y == 3) & (p >= 0) & (p <= 1)).sum()),
        "abnormal_binary": _binary(y, p),
    }
    rng = np.random.default_rng(seed)
    b_f1, b_k = [], []
    for _ in range(n_boot):
        i = rng.integers(0, len(y), len(y))
        b_f1.append(f1_score(y[i], pp[i], labels=LABELS, average="macro", zero_division=0))
        b_k.append(cohen_kappa_score(y[i], kappa_input[i], labels=LABELS, weights="quadratic"))
    out["macro_f1_boot95"] = [float(np.percentile(b_f1, 2.5)), float(np.percentile(b_f1, 97.5))]
    out["kappa_quadratic_boot95"] = [float(np.percentile(b_k, 2.5)), float(np.percentile(b_k, 97.5))]
    return out


def _binary(y, p) -> dict:
    """Normal vs abnormal: R0 is exactly the indexers' own "normal" tag, so this
    outcome does not depend on the study-defined R1-R3 rule."""
    t = y > 0
    valid = p >= 0
    q = np.where(valid, p > 0, ~t)  # a failure is scored as wrong
    tp, tn = int((t & q).sum()), int((~t & ~q).sum())
    fp, fn = int((~t & q).sum()), int((t & ~q).sum())
    return {"tp": tp, "tn": tn, "fp": fp, "fn": fn, "accuracy": (tp + tn) / len(y),
            "sensitivity": tp / max(tp + fn, 1), "specificity": tn / max(tn + fp, 1),
            "sensitivity_wilson95": wilson(tp, max(tp + fn, 1)),
            "specificity_wilson95": wilson(tn, max(tn + fp, 1))}


def mcnemar_exact(y_true, a, b) -> dict:
    """Paired exact McNemar test on correct/incorrect between two methods."""
    y, a, b = map(np.asarray, (y_true, a, b))
    ca, cb = a == y, b == y
    n10, n01 = int((ca & ~cb).sum()), int((~ca & cb).sum())
    n = n10 + n01
    p = 1.0 if n == 0 else float(binomtest(n10, n, 0.5).pvalue)
    return {"a_only_correct": n10, "b_only_correct": n01, "p_value": p}

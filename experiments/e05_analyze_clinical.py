"""Compute every clinical result from the saved per-report predictions. Nothing is typed in by hand."""
import json
from pathlib import Path

import numpy as np
import pandas as pd

from metrics import mcnemar_exact, summarize

ROOT = Path(__file__).resolve().parents[1]
MODEL = "qwen2.5-14b"
BASE = "fewshot_schema"


def jsonl(path):
    d = pd.DataFrame([json.loads(x) for x in path.open(encoding="utf8")])
    d["uid"] = d.uid.astype(str)
    return d.drop_duplicates("uid").set_index("uid")


def table(path):
    return pd.read_csv(path, dtype={"uid": str}).set_index("uid")


def analyse(name, data_dir, out_dir, methods, uids=None, sites=None):
    test = pd.read_csv(data_dir / "test.csv", dtype={"uid": str}).set_index("uid")
    few = {e["uid"] for e in json.loads((data_dir / "few_shot.json").read_text())}
    assert not few & set(test.index), "few-shot examples must not be in the test split"
    if uids is None:
        uids = list(test.index)
    y = test.loc[uids, "label"].values
    out = {"cohort": name, "n_test": len(uids), "class_counts": {f"R{k}": int((y == k).sum()) for k in range(4)}, "methods": {}, "paired": {}}
    preds = {}
    for label, frame in methods.items():
        missing = set(uids) - set(frame.index)
        assert not missing, f"{label} is missing {len(missing)} reports"
        p = frame.loc[uids, "pred"].astype(int).values
        preds[label] = p
        s = summarize(y, p)
        if "attempts" in frame:
            s["latency_s_median"] = float(frame.loc[uids, "latency_s"].median())
            s["latency_s_p95"] = float(frame.loc[uids, "latency_s"].quantile(0.95))
            s["reports_needing_retry"] = int((frame.loc[uids, "attempts"] > 1).sum())
        out["methods"][label] = s
    for other in preds:
        if other != BASE:
            out["paired"][f"{BASE}_vs_{other}"] = mcnemar_exact(y, preds[BASE], preds[other])
    if sites is not None:
        out["by_site"] = {}
        for site in sorted(set(test.loc[uids, "site"])):
            mask = (test.loc[uids, "site"] == site).values
            out["by_site"][site] = {m: {k: v for k, v in summarize(y[mask], preds[m][mask], n_boot=1).items()
                                        if k in ("n", "accuracy", "macro_f1", "kappa_quadratic", "under_triage", "r3_missed_as_r0_r1")}
                                    for m in preds}
    runs = out_dir / "biobert_runs.json"
    if runs.exists():
        out["biobert_runs"] = json.loads(runs.read_text())
    (out_dir / "summary.json").write_text(json.dumps(out, indent=2))
    print(f"\n=== {name} n={len(uids)} {out['class_counts']}")
    for m, s in out["methods"].items():
        print(f"{m:18s} acc {s['accuracy']:.3f} [{s['accuracy_wilson95'][0]:.3f},{s['accuracy_wilson95'][1]:.3f}] fail {s['n_failed']} mP {s['macro_precision']:.3f} mR {s['macro_recall']:.3f} "
              f"mF1 {s['macro_f1']:.3f} wF1 {s['weighted_f1']:.3f} qk {s['kappa_quadratic']:.3f} under {s['under_triage']} over {s['over_triage']} nonadj {s['non_adjacent_errors']} R3miss {s['r3_missed_as_r0_r1']}")
    print(out["paired"])
    return out


K_DATA, K_OUT = ROOT / "data/processed/ktas", ROOT / "results/clinical/ktas"
analyse("ktas", K_DATA, K_OUT, {
    "rule": table(K_OUT / "rule_test.csv"), "linear": table(K_OUT / "linear_test.csv"), "biobert": table(K_OUT / "biobert_test.csv"),
    "zeroshot_schema": jsonl(K_OUT / f"llm_zeroshot_schema__{MODEL}__test.jsonl"),
    "fewshot_freeform": jsonl(K_OUT / f"llm_fewshot_freeform__{MODEL}__test.jsonl"),
    "fewshot_schema": jsonl(K_OUT / f"llm_fewshot_schema__{MODEL}__test.jsonl"),
    "nurse": table(K_OUT / "nurse_test.csv")}, sites=True)

I_DATA, I_OUT = ROOT / "data/processed", ROOT / "results/clinical"
subset = pd.read_csv(I_DATA / "test_subset_400.csv", dtype={"uid": str}).uid.tolist()
analyse("iu", I_DATA, I_OUT, {
    "rule": table(I_OUT / "rule_test.csv"), "biobert": table(I_OUT / "biobert_test.csv"),
    "zeroshot_schema": jsonl(I_OUT / f"llm_zeroshot_schema__{MODEL}__test.jsonl"),
    "fewshot_schema": jsonl(I_OUT / f"llm_fewshot_schema__{MODEL}__test.jsonl")}, uids=subset)

ocr = I_OUT / "ocr_runs.jsonl"
if ocr.exists():
    rows = [json.loads(x) for x in ocr.open(encoding="utf8")]
    res = {}
    lab = np.array([x["label"] for x in rows])
    digital = np.array([x["digital"]["pred"] for x in rows])
    for v in ("digital", "scan", "degraded"):
        r = [x[v] for x in rows]
        p = np.array([q["pred"] for q in r])
        cer = [q["cer"] for q in r]
        res[v] = {"n": len(r), "routed_to_ocr": sum(q["method"] == "ocr" for q in r), "cer_mean": float(np.mean(cer)), "cer_median": float(np.median(cer)),
                  "cer_p95": float(np.percentile(cer, 95)), "accuracy": float((p == lab).mean()), "failed": int((p < 0).sum()),
                  "same_prediction_as_digital": float((p == digital).mean())}
    (I_OUT / "ocr_summary.json").write_text(json.dumps(res, indent=2))
    print(json.dumps(res, indent=1))

"""Non-LLM comparators on the triage cohort, fit on train only:
  rule:   vital-sign and keyword thresholds written from general triage practice, checked on dev
  linear: TF-IDF of the record with logistic regression
Also the nurse's own KTAS at triage (real human comparator, not fit here)."""
import json
import re
from pathlib import Path

import pandas as pd
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import make_pipeline

from metrics import summarize

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data/processed/ktas"
OUT = ROOT / "results/clinical/ktas"
OUT.mkdir(parents=True, exist_ok=True)
URGENT = r"chest pain|dyspnea|short of breath|sob\b|syncope|seizure|unconscious|arrest|hemiparesis|stroke|massive|hematemesis|melena|anaphyl|suicid|overdose|intoxic"
MODERATE = r"abdominal pain|abd pain|fever|vomit|dizz|headache|bleeding|fracture|fall|tca|trauma|laceration|palpitation|weakness|back pain|flank"


def num(pattern, text):
    m = re.search(pattern, text)
    return float(m.group(1)) if m else None


def rule(text: str) -> int:
    t = text.lower()
    complaint = t.split("\n")[0]
    sbp, hr, rr = num(r"bp (\d+)", t), num(r"hr (\d+)", t), num(r"rr (\d+)", t)
    spo2, temp = num(r"spo2 (\d+)", t), num(r"temperature ([\d.]+)", t)
    pain = num(r"numeric rating (\d+)", t)
    if "unresponsive" in t or "responds to" in t or (spo2 and spo2 < 92) or (sbp and sbp < 90) or (hr and hr > 130) or (rr and rr > 30) or re.search(URGENT, complaint):
        return 3
    if (pain and pain >= 7) or (temp and temp >= 39) or (hr and hr > 110) or (sbp and sbp > 180) or "ambulance" in t or re.search(MODERATE, complaint):
        return 2
    if pain and pain >= 4:
        return 1
    return 1 if pain or "injury presentation" in t and "non-injury" not in t else 0


frames = {s: pd.read_csv(DATA / f"{s}.csv", dtype={"uid": str}) for s in ("train", "dev", "test")}
linear = make_pipeline(TfidfVectorizer(ngram_range=(1, 2), min_df=2, sublinear_tf=True),
                       LogisticRegression(C=3.0, max_iter=3000, class_weight="balanced", random_state=42))
linear.fit(frames["train"].text, frames["train"].label)
for split in ("dev", "test"):
    df = frames[split]
    y = df.label.values
    preds = {"rule": df.text.map(rule).values, "linear": linear.predict(df.text), "nurse": df.nurse_pred.values}
    for name, p in preds.items():
        out = df[["uid", "label", "site"]].copy()
        out["pred"] = p
        out.to_csv(OUT / f"{name}_{split}.csv", index=False)
        s = summarize(y, p, n_boot=2000 if split == "test" else 1)
        (OUT / f"{name}_{split}.json").write_text(json.dumps(s, indent=2))
        if split == "dev":
            print(split, name, round(s["accuracy"], 3), "macroF1", round(s["macro_f1"], 3), "qk", round(s["kappa_quadratic"], 3))

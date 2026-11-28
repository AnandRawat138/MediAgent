"""Build the evaluation cohort and frozen splits from the real IU reports."""
import hashlib
import json
from pathlib import Path

import pandas as pd
from sklearn.model_selection import train_test_split

from labeling import mesh_to_risk

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "data/raw/indiana_reports.csv"
OUT = ROOT / "data/processed"
OUT.mkdir(parents=True, exist_ok=True)

df = pd.read_csv(RAW, dtype=str).fillna("")
n_raw = len(df)


def compose(r) -> str:
    parts = []
    for name, col in [("INDICATION", "indication"), ("COMPARISON", "comparison"),
                      ("FINDINGS", "findings"), ("IMPRESSION", "impression")]:
        if r[col].strip():
            parts.append(f"{name}: {r[col].strip()}")
    return "\n".join(parts)


no_text = (df.findings.str.strip() == "") & (df.impression.str.strip() == "")
df = df[~no_text].copy()
n_no_text = int(no_text.sum())
df["label"] = df.MeSH.map(mesh_to_risk)
n_no_label = int(df.label.isna().sum())
df = df[df.label.notna()].copy()
df["label"] = df.label.astype(int)
df["text"] = df.apply(compose, axis=1)
# The same text under two uids must not straddle splits.
before = len(df)
df = df.drop_duplicates("text")
n_dup = before - len(df)

train, rest = train_test_split(df, test_size=0.40, stratify=df.label, random_state=42)
dev, test = train_test_split(rest, test_size=0.75, stratify=rest.label, random_state=42)
for name, part in [("train", train), ("dev", dev), ("test", test)]:
    part[["uid", "MeSH", "label", "text"]].to_csv(OUT / f"{name}.csv", index=False)

manifest = {
    "source": "Indiana University Chest X-ray Collection reports (Demner-Fushman et al., 2016), "
              "indiana_reports.csv via huggingface.co/datasets/sasi2004/chest-xrays-indiana-university",
    "raw_sha256": hashlib.sha256(RAW.read_bytes()).hexdigest(),
    "n_raw": n_raw, "excluded_no_text": n_no_text, "excluded_no_usable_indexing": n_no_label,
    "excluded_duplicate_text": n_dup, "n_cohort": len(df),
    "splits": {n: {"n": len(p), **{f"R{k}": int((p.label == k).sum()) for k in range(4)}}
               for n, p in [("train", train), ("dev", dev), ("test", test)]},
    "labeling_rule_sha256": hashlib.sha256((Path(__file__).parent / "labeling.py").read_bytes()).hexdigest(),
    "chars_median": int(df.text.str.len().median()),
}
(OUT / "manifest.json").write_text(json.dumps(manifest, indent=2))
print(json.dumps(manifest, indent=2))

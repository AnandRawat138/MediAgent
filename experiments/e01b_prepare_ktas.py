"""Primary clinical cohort: Moon et al., PLOS ONE 2019 (doi:10.1371/journal.pone.0216972), S1 Data.

Each row becomes the triage record a clinician would have at the time of triage. Later or
leaking fields are withheld: Diagnosis in ED, Disposition, Length of stay, KTAS_RN, Error_group,
mistriage, KTAS duration. The reference is KTAS_expert, set by three triage experts.

KTAS levels map onto the study's four ordinal classes. KTAS 1 and 2 are merged only because the
architecture's risk scheme has four classes; level-level results are not claimed.
  R3 = KTAS 1-2 (resuscitation, emergent)   R2 = KTAS 3 (urgent)
  R1 = KTAS 4 (less urgent)                 R0 = KTAS 5 (non-urgent)
"""
import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.model_selection import train_test_split

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "data/raw/ktas/moon2019_s1.xlsx"
OUT = ROOT / "data/processed/ktas"
OUT.mkdir(parents=True, exist_ok=True)
KTAS_TO_RISK = {1: 3, 2: 3, 3: 2, 4: 1, 5: 0}
ARRIVAL = {1: "walk-in", 2: "public ambulance (119)", 3: "private car", 4: "private ambulance", 5: "public transport or police", 6: "wheelchair", 7: "other"}
MENTAL = {1: "alert", 2: "responds to voice", 3: "responds to pain", 4: "unresponsive"}

df = pd.read_excel(RAW)
n_raw = len(df)


def vital(value, unit: str = "") -> str:
    number = pd.to_numeric(value, errors="coerce")
    return "not recorded" if pd.isna(number) else f"{number:g}{unit}"


def render(r) -> str:
    pain = f"yes, numeric rating {vital(r.NRS_pain)}/10" if r.Pain == 1 and not pd.isna(r.NRS_pain) else ("yes, not rated" if r.Pain == 1 else "no")
    return "\n".join([
        f"CHIEF COMPLAINT: {str(r.Chief_complain).strip()}",
        f"PATIENT: {vital(r.Age)} years old, {'female' if r.Sex == 1 else 'male'}",
        f"ARRIVAL: {ARRIVAL.get(r._5, 'other')}; {'injury' if r.Injury == 2 else 'non-injury'} presentation",
        f"MENTAL STATUS: {MENTAL.get(r.Mental, 'not recorded')}",
        f"PAIN: {pain}",
        f"VITAL SIGNS: BP {vital(r.SBP)}/{vital(r.DBP)} mmHg, HR {vital(r.HR)}/min, RR {vital(r.RR)}/min, temperature {vital(r.BT)} C, SpO2 {vital(r.Saturation, '%')}",
    ])


df["uid"] = [f"K{i + 1:04d}" for i in range(len(df))]
df["text"] = [render(r) for r in df.itertuples()]
df["label"] = df.KTAS_expert.map(KTAS_TO_RISK).astype(int)
df["nurse_pred"] = df.KTAS_RN.map(KTAS_TO_RISK).astype(int)
df["site"] = df.Group.map({1: "local", 2: "regional"})
keep = ["uid", "site", "KTAS_expert", "KTAS_RN", "nurse_pred", "label", "text"]
train, rest = train_test_split(df, test_size=0.40, stratify=df.label, random_state=42)
dev, test = train_test_split(rest, test_size=0.75, stratify=rest.label, random_state=42)
for name, part in [("train", train), ("dev", dev), ("test", test)]:
    part[keep].to_csv(OUT / f"{name}.csv", index=False)

manifest = {
    "source": "Moon SH et al. PLOS ONE 2019;14(9):e0216972, S1 Data (CC BY 4.0)",
    "raw_sha256": hashlib.sha256(RAW.read_bytes()).hexdigest(), "n": n_raw,
    "sites": df.site.value_counts().to_dict(), "ktas_expert": df.KTAS_expert.value_counts().sort_index().to_dict(),
    "missing_values": {c: int(pd.to_numeric(df[c], errors="coerce").isna().sum()) for c in ["SBP", "DBP", "HR", "RR", "BT", "Saturation"]},
    "splits": {n: {"n": len(p), **{f"R{k}": int((p.label == k).sum()) for k in range(4)}} for n, p in [("train", train), ("dev", dev), ("test", test)]},
}
(OUT / "manifest.json").write_text(json.dumps(manifest, indent=2, default=int))
print(json.dumps(manifest, indent=1, default=int))
print(df.text.iloc[0])
print("median chars", int(np.median(df.text.str.len())))

"""Rule-based baseline: keywords with sentence-level negation. Terms were chosen from the
rubric wording; only train/dev reports were inspected while writing them."""
import json
import re
from pathlib import Path

import pandas as pd

from metrics import summarize

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "results" / "clinical"
OUT.mkdir(parents=True, exist_ok=True)

R3 = r"pneumothorax|pneumonia|consolidation|pulmonary edema|edema|mass\b|aneurysm|heart failure|pericardial effusion|cavitary|cavitation|tuberculosis|subcutaneous emphysema|dislocation|mediastinal shift|pneumoperitoneum|free air"
R2 = r"opacit|nodule|effusion|infiltrate|airspace|congestion|fracture|interstitial|fibrosis|bronchiectasis|foreign body|lymphadenopathy|volume loss|density|lucency|cyst"
R1 = r"granuloma|calcif|spondylo|degenerative|scoliosis|kyphosis|tortuous|atherosclero|atelectasis|cardiomegaly|enlarged|hyperinflat|hyperexpan|emphysema|copd|chronic|scar|osteophyte|sternotomy|catheter|pacemaker|stent|clips|postsurgical|postoperative|hernia|deformity|eventration|blunt"
NEG = r"\b(no|without|negative for|free of|clear of|absence of|not|resolved|resolution of)\b"


def affirmed(sentence: str, pattern: str) -> bool:
    for m in re.finditer(pattern, sentence):
        if not re.search(NEG, sentence[:m.start()]):
            return True
    return False


def classify(text: str) -> int:
    sentences = re.split(r"(?<=[.;])\s+|\n", text.lower())
    sentences = [s for s in sentences if not s.startswith(("indication:", "comparison:"))]
    tier = 0
    for s in sentences:
        if affirmed(s, R3):
            return 3
        if affirmed(s, R2):
            tier = max(tier, 2)
        elif affirmed(s, R1):
            tier = max(tier, 1)
    return tier


for split in ("dev", "test"):
    df = pd.read_csv(ROOT / f"data/processed/{split}.csv", dtype={"uid": str}).fillna("")
    df["pred"] = df.text.map(classify)
    df[["uid", "label", "pred"]].to_csv(OUT / f"rule_{split}.csv", index=False)
    s = summarize(df.label.values, df.pred.values)
    (OUT / f"rule_{split}.json").write_text(json.dumps(s, indent=2))
    if split == "dev":
        print(split, round(s["accuracy"], 3), round(s["macro_f1"], 3), round(s["kappa_quadratic"], 3))

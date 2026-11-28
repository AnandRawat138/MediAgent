"""Run a pipeline configuration over a split. Resumable; every raw response is kept.
The analyzer here is the same class the application uses."""
import argparse
import json
import random
import sys
import time
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from mediagent.modules.reports.pipeline import LLMConfig, ReportAnalyzer  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("--cohort", choices=("iu", "ktas"), default="ktas")
ap.add_argument("--config", choices=("fewshot_schema", "zeroshot_schema", "fewshot_freeform"), required=True)
ap.add_argument("--model", default="qwen2.5:14b")
ap.add_argument("--split", default="test")
ap.add_argument("--limit", type=int, default=0)
ap.add_argument("--subset", default="", help="csv with a uid column: run only these reports")
a = ap.parse_args()

DATA = ROOT / "data/processed" / ("ktas" if a.cohort == "ktas" else "")
OUT = ROOT / "results" / "clinical" / ("ktas" if a.cohort == "ktas" else "")
OUT.mkdir(parents=True, exist_ok=True)
FEW = DATA / "few_shot.json"
CATEGORY = {0: "routine", 1: "low", 2: "moderate", 3: "high"}
CONFIGS = {  # name: (few_shot, schema)
    "fewshot_schema": (True, True),    # the MediAgent configuration
    "zeroshot_schema": (False, True),  # ablation: no examples
    "fewshot_freeform": (True, False),  # ablation: no schema constraint or validation
}


def few_shot_examples() -> list[dict]:
    """Two per class from the dev split only, never from the test split."""
    if FEW.exists():
        return json.loads(FEW.read_text())
    dev = pd.read_csv(DATA / "dev.csv", dtype={"uid": str}).fillna("")
    dev = dev[dev.text.str.len() < 700]
    rng = random.Random(42)
    out = []
    for k in range(4):
        rows = dev[dev.label == k].to_dict("records")
        for r in rng.sample(rows, 2):
            out.append({"uid": r["uid"], "text": r["text"], "category": CATEGORY[k]})
    FEW.write_text(json.dumps(out, indent=2))
    return out


examples = few_shot_examples()
few, schema = CONFIGS[a.config]
analyzer = ReportAnalyzer(LLMConfig(name=a.config, model=a.model, few_shot=few, schema=schema, rubric="triage" if a.cohort == "ktas" else "radiology"), examples)
df = pd.read_csv(DATA / f"{a.split}.csv", dtype={"uid": str}).fillna("")
excluded = {e["uid"] for e in examples}
df = df[~df.uid.isin(excluded)]
if a.subset:
    df = df[df.uid.isin(set(pd.read_csv(a.subset, dtype={"uid": str}).uid))]
if a.limit:
    df = df.sample(a.limit, random_state=42)
tag = f"{a.config}__{a.model.replace(':', '-')}__{a.split}" + (f"__n{a.limit}" if a.limit else "")
path = OUT / f"llm_{tag}.jsonl"
done = {json.loads(line)["uid"] for line in path.open(encoding="utf8")} if path.exists() else set()
start = time.time()
with path.open("a", encoding="utf8") as fh:
    for i, r in enumerate(df.itertuples(), 1):
        if r.uid in done:
            continue
        res = analyzer.analyze(r.text)
        fh.write(json.dumps({"uid": r.uid, "label": int(r.label), "pred": res.risk_ordinal, "status": res.status,
                             "attempts": res.attempts, "latency_s": res.latency_s, "error": res.error,
                             "analysis": res.analysis, "raw": res.raw}) + "\n")
        fh.flush()
        if i % 50 == 0:
            print(tag, i, len(df), f"{(time.time() - start) / max(i - len(done), 1):.2f}s/report", flush=True)
print("finished", tag)

"""Fine-tune BioBERT on the real training split. Three seeds; epoch chosen on the dev split."""
import json
import random
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd
import torch
from torch.utils.data import DataLoader, TensorDataset
from transformers import BertForSequenceClassification, BertTokenizer, get_linear_schedule_with_warmup

from metrics import summarize

COHORT = sys.argv[1] if len(sys.argv) > 1 else "ktas"
ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data/processed" / ("ktas" if COHORT == "ktas" else "")
OUT = ROOT / "results" / "clinical" / ("ktas" if COHORT == "ktas" else "")
OUT.mkdir(parents=True, exist_ok=True)
CKPT = "dmis-lab/biobert-base-cased-v1.1"
EPOCHS, BATCH, LR, MAXLEN = 4, 16, 3e-5, 512
device = "cuda" if torch.cuda.is_available() else "cpu"
assert device == "cuda", "BioBERT baseline is trained on the GPU"
tok = BertTokenizer.from_pretrained(CKPT, do_lower_case=False)


def load(split: str):
    df = pd.read_csv(DATA / f"{split}.csv", dtype={"uid": str}).fillna("")
    enc = tok(df.text.tolist(), truncation=True, max_length=MAXLEN, padding="max_length", return_tensors="pt")
    return df, TensorDataset(enc["input_ids"], enc["attention_mask"], torch.tensor(df.label.values))


train_df, train_ds = load("train")
dev_df, dev_ds = load("dev")
test_df, test_ds = load("test")
truncated = int(sum(len(tok(t).input_ids) > MAXLEN for t in test_df.text))


def predict(model, ds) -> np.ndarray:
    model.eval()
    out = []
    with torch.no_grad(), torch.autocast("cuda"):
        for ids, mask, _ in DataLoader(ds, batch_size=32):
            out.append(model(input_ids=ids.to(device), attention_mask=mask.to(device)).logits.argmax(-1).cpu().numpy())
    return np.concatenate(out)


runs = []
for seed in (42, 43, 44):
    random.seed(seed); np.random.seed(seed); torch.manual_seed(seed); torch.cuda.manual_seed_all(seed)
    model = BertForSequenceClassification.from_pretrained(CKPT, num_labels=4).to(device)
    opt = torch.optim.AdamW(model.parameters(), lr=LR, weight_decay=0.01)
    loader = DataLoader(train_ds, batch_size=BATCH, shuffle=True, generator=torch.Generator().manual_seed(seed))
    total = EPOCHS * len(loader)
    sched = get_linear_schedule_with_warmup(opt, int(0.1 * total), total)
    scaler = torch.amp.GradScaler("cuda")
    best = {"dev_macro_f1": -1.0}
    start = time.time()
    for epoch in range(1, EPOCHS + 1):
        model.train()
        for ids, mask, y in loader:
            opt.zero_grad()
            with torch.autocast("cuda"):
                loss = model(input_ids=ids.to(device), attention_mask=mask.to(device), labels=y.to(device)).loss
            scaler.scale(loss).backward()
            scaler.unscale_(opt)
            torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
            scaler.step(opt)
            scaler.update()
            sched.step()
        dev = summarize(dev_df.label.values, predict(model, dev_ds), n_boot=1)
        print(f"seed {seed} epoch {epoch} dev acc {dev['accuracy']:.3f} macroF1 {dev['macro_f1']:.3f}", flush=True)
        if dev["macro_f1"] > best["dev_macro_f1"]:
            best = {"dev_macro_f1": dev["macro_f1"], "dev_accuracy": dev["accuracy"], "epoch": epoch, "pred": predict(model, test_ds)}
    runs.append({"seed": seed, **best, "train_seconds": time.time() - start})
    del model, opt
    torch.cuda.empty_cache()

for r in runs:
    frame = test_df[["uid", "label"]].copy()
    frame["pred"] = r["pred"]
    frame.to_csv(OUT / f"biobert_seed{r['seed']}_test.csv", index=False)
primary = max(runs, key=lambda r: r["dev_macro_f1"])
frame = test_df[["uid", "label"]].copy()
frame["pred"] = primary["pred"]
frame.to_csv(OUT / "biobert_test.csv", index=False)
per_seed = [summarize(test_df.label.values, r["pred"], n_boot=1) for r in runs]
(OUT / "biobert_test.json").write_text(json.dumps(summarize(test_df.label.values, primary["pred"]), indent=2))
(OUT / "biobert_runs.json").write_text(json.dumps({
    "checkpoint": CKPT, "epochs": EPOCHS, "batch": BATCH, "lr": LR, "max_len": MAXLEN, "n_train": len(train_df),
    "test_reports_truncated": truncated, "primary_seed": primary["seed"],
    "seeds": [{k: v for k, v in r.items() if k != "pred"} for r in runs],
    "test_accuracy_per_seed": [s["accuracy"] for s in per_seed], "test_macro_f1_per_seed": [s["macro_f1"] for s in per_seed],
    "test_kappa_per_seed": [s["kappa_quadratic"] for s in per_seed]}, indent=2))
print("done", [round(s["accuracy"], 4) for s in per_seed])

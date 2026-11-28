"""Confusion matrices for the primary cohort, drawn from the saved predictions."""
import json
from pathlib import Path

import matplotlib
import matplotlib.pyplot as plt
import numpy as np

matplotlib.use("Agg")
ROOT = Path(__file__).resolve().parents[1]
s = json.loads((ROOT / "results/clinical/ktas/summary.json").read_text())
plt.rcParams.update({"font.family": "serif", "font.size": 8})
panels = [("fewshot_schema", "MediAgent pipeline (few-shot, schema)"), ("nurse", "Triage nurses at the time"), ("biobert", "Fine-tuned BioBERT")]
fig, axes = plt.subplots(1, 3, figsize=(7.0, 2.6))
labels = ["R0", "R1", "R2", "R3"]
for ax, (key, title) in zip(axes, panels):
    cm = np.array(s["methods"][key]["confusion_matrix_failed_first"])  # column 0 = failed outputs
    failed, cm = cm[:, 0], cm[:, 1:]
    ax.imshow(cm, cmap="Blues")
    for i in range(4):
        for j in range(4):
            ax.text(j, i, cm[i, j], ha="center", va="center", color="white" if cm[i, j] > cm.max() * 0.55 else "black", fontsize=7)
    ax.set_xticks(range(4), labels)
    ax.set_yticks(range(4), labels)
    ax.set_xlabel("Assigned")
    ax.set_title(title + (f"\n({failed.sum()} failed outputs)" if failed.sum() else ""), fontsize=7)
axes[0].set_ylabel("Expert reference")
fig.tight_layout()
out = ROOT / "paper" / "figures"
fig.savefig(out / "fig_confusion.pdf")
fig.savefig(ROOT / "results/figures/fig_confusion.png", dpi=300)
print("ok")

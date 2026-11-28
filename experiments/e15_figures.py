"""All data figures of the paper, drawn from the saved result files with one validated palette.

Palette: categorical slots blue / orange / aqua / violet (validated with the dataviz validator,
light mode; aqua is below 3:1 contrast, so every aqua mark is directly labelled). Red is used
only as the status colour for a failure (conflict or lost event) and always with a text label.
Legends sit outside the plotting area so they never cover data.
"""
import json
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
RES = ROOT / "results"
OUTS = [ROOT / "paper" / "figures", RES / "figures"]
for o in OUTS:
    o.mkdir(parents=True, exist_ok=True)

BLUE, ORANGE, AQUA, VIOLET = "#2a78d6", "#eb6834", "#1baf7a", "#6250d6"
RED, GREY, INK, MUTED, GRID = "#e34948", "#8a8984", "#0b0b0b", "#52514e", "#e4e3df"
plt.rcParams.update({
    "font.family": "serif", "font.size": 8, "axes.titlesize": 8.5, "axes.labelsize": 8,
    "axes.edgecolor": MUTED, "axes.labelcolor": INK, "xtick.color": MUTED, "ytick.color": MUTED,
    "axes.spines.top": False, "axes.spines.right": False, "axes.grid": True, "grid.color": GRID,
    "grid.linewidth": 0.6, "axes.axisbelow": True, "legend.frameon": False, "pdf.fonttype": 42})


def save(fig, name):
    for o in OUTS:
        fig.savefig(o / f"{name}.pdf", bbox_inches="tight")
        fig.savefig(o / f"{name}.png", dpi=300, bbox_inches="tight")
    plt.close(fig)
    print("wrote", name)


sys_ = json.loads((RES / "system_summary.json").read_text())

# ---------------------------------------------------------------- concurrency
conc = sys_["concurrency"]
ORDER = [("none", 1, "No coordination", GREY), ("none", 4, "No coordination", GREY),
         ("local", 1, "Process-local lock", ORANGE), ("local", 4, "Process-local lock", ORANGE),
         ("redis", 4, "Redis mutex, 5 s lease", VIOLET), ("redis_ttl60", 4, "Redis mutex, 60 s lease", VIOLET),
         ("tx", 4, "Single transaction", BLUE), ("cas", 4, "Conditional update", BLUE),
         ("unique", 4, "Unique index", BLUE), ("redis_cas", 4, "Redis mutex + conditional update", BLUE)]
FAMILY = {GREY: "No coordination", ORANGE: "Application-level lock", VIOLET: "Distributed lease alone",
          BLUE: "Transition validated in the database"}
fig, axes = plt.subplots(1, 2, figsize=(7.2, 3.3), sharey=True)
for ax, wl, title in zip(axes, ("listing", "hot"), ("Listing workload (546 free beds)", "Hot-spot workload (20 beds)")):
    rows = [(m, w, lab, col) for m, w, lab, col in ORDER if f"{wl}|{m}|{w}" in conc]
    for i, (m, w, lab, col) in enumerate(rows):
        v = conc[f"{wl}|{m}|{w}"]
        mean = v["conflicts_mean"]
        if mean > 0:
            ax.barh(i, mean, color=col, height=0.62, edgecolor="white", linewidth=0.8)
            ax.plot([v["conflicts_min"], v["conflicts_max"]], [i, i], color=INK, lw=0.9)
            ax.plot([v["conflicts_min"]] * 2, [i - 0.13, i + 0.13], color=INK, lw=0.9)
            ax.plot([v["conflicts_max"]] * 2, [i - 0.13, i + 0.13], color=INK, lw=0.9)
            ax.text(v["conflicts_max"] + 4, i, f"{mean:.0f}", va="center", fontsize=7.5, color=INK)
        else:
            ax.plot(0, i, marker="o", ms=6.5, color=col, mec="white", mew=1.0, clip_on=False, zorder=3)
            ax.text(7, i, "0 in all runs", va="center", fontsize=7, color=MUTED)
    ax.set_yticks(range(len(rows)))
    ax.set_yticklabels([f"{lab} ({w} proc.)" for _, w, lab, _ in rows], fontsize=7.5)
    ax.set_title(title, color=INK)
    ax.set_xlim(0, 225)
    ax.grid(axis="y", visible=False)
    ax.set_xlabel("Conflicting confirmations per run")
axes[0].invert_yaxis()
handles = [plt.Rectangle((0, 0), 1, 1, color=c) for c in FAMILY]
fig.legend(handles, FAMILY.values(), loc="upper center", ncol=4, fontsize=7.5, bbox_to_anchor=(0.5, 1.07), handlelength=1.2, columnspacing=1.4)
fig.text(0.99, -0.02, "Bar: mean of 5 runs; whisker: min–max", ha="right", fontsize=7, color=MUTED)
fig.tight_layout()
save(fig, "fig_conflicts")

# ---------------------------------------------------------------- events
ev = sys_["events"]
cfg = {c["name"]: c for c in ev["configs"]}
names = [("memory_1w", "In-memory bus\n1 process", GREY), ("memory_4w", "In-memory bus\n4 processes", ORANGE),
         ("outbox_redis_4w", "Outbox + Redis\n4 processes", BLUE)]
fig, (ax, ax2) = plt.subplots(1, 2, figsize=(7.2, 2.9), gridspec_kw={"width_ratios": [1.35, 1]})
groups = [("bed", "Bed-hold\nnotifications"), ("rx_sourced", "Medicine-sourcing\nresults")]
width = 0.26
for j, (key, glab) in enumerate(groups):
    for k, (name, lab, col) in enumerate(names):
        c = cfg[name]
        n = c["runs"]["bed" if key == "bed" else "rx"]
        got = c["ws_received"][key]
        x = j + (k - 1) * width
        ax.bar(x, 100 * got / n, width=width * 0.92, color=col, edgecolor="white", linewidth=0.8)
        ax.text(x, 100 * got / n + 2, f"{got}/{n}", ha="center", va="bottom", fontsize=6.2, color=INK, rotation=0)
ax.set_xticks(range(len(groups)), [g for _, g in groups])
ax.set_ylim(0, 118)
ax.set_yticks([0, 25, 50, 75, 100])
ax.set_ylabel("Delivered to the user's socket (%)")
ax.set_title("Delivery to connected users", color=INK)
ax.grid(axis="x", visible=False)
ax.legend([plt.Rectangle((0, 0), 1, 1, color=c) for _, _, c in names], [l.replace("\n", ", ") for _, l, _ in names],
          loc="upper center", bbox_to_anchor=(0.5, -0.2), ncol=3, fontsize=7, handlelength=1.0, columnspacing=1.0)
crash = ev["crash"]
rows = []
for dur, lab in (("direct", "In-memory bus"), ("outbox", "Outbox")):
    runs = [c for c in crash if c["durability"] == dur]
    rows.append((dur, f"{lab}\n{sum(c['holds_committed'] for c in runs)} committed"))
for i, (dur, lab) in enumerate(rows):
    runs = [c for c in crash if c["durability"] == dur]
    committed = sum(c["holds_committed"] for c in runs)
    lost = sum(c["lost"] for c in runs)
    ok = committed - lost
    ax2.barh(i, ok, color=BLUE, height=0.55, edgecolor="white", linewidth=0.8)
    if lost:
        ax2.barh(i, lost, left=ok, color=RED, height=0.55, edgecolor="white", linewidth=0.8)
    if ok >= 70:
        ax2.text(ok / 2, i, f"{ok} delivered", ha="center", va="center", fontsize=7, color="white")
    else:  # segment too short for its label: put it just below the bar (y axis is inverted)
        ax2.text(1, i + 0.33, f"{ok} delivered", ha="left", va="top", fontsize=7, color=INK)
    if lost:
        ax2.text(ok + lost / 2, i, f"{lost} lost", ha="center", va="center", fontsize=7, color="white", fontweight="bold")
    else:
        ax2.text(committed + 3, i, "0 lost", va="center", fontsize=7, color=INK)
ax2.set_yticks(range(len(rows)), [r[1] for r in rows])
ax2.invert_yaxis()
ax2.set_xlim(0, 215)
ax2.set_xlabel(f"Committed holds\n(sum of {len([c for c in crash if c['durability'] == 'outbox'])} crash runs per design)")
ax2.set_title("Server killed mid-burst, then restarted", color=INK)
ax2.grid(axis="y", visible=False)
fig.tight_layout()
save(fig, "fig_events")

# ---------------------------------------------------------------- load
load = sys_["load"]
vus = sorted(load, key=int)
x = [int(v) for v in vus]
fig, (ax, ax2) = plt.subplots(1, 2, figsize=(7.2, 2.6))
for key, lab, col, mk in (("p99", "99th percentile", AQUA, "^"), ("p95", "95th percentile", ORANGE, "s"), ("med", "Median", BLUE, "o")):
    ys = [load[v][key] for v in vus]
    ax.plot(x, ys, marker=mk, color=col, lw=2, ms=6, mec="white", mew=1.0)
    ax.text(x[-1] + 45, ys[-1], lab, va="center", fontsize=7, color=INK)
ax.set_yscale("log")
ax.set_xlim(40, 1330)
ax.set_xticks(x)
ax.set_xlabel("Concurrent virtual users")
ax.set_ylabel("Response time (ms, log scale)")
ax.set_title("Latency", color=INK)
rps = [load[v]["rps"] for v in vus]
ax2.errorbar(x, rps, yerr=[[load[v]["rps"] - load[v]["rps_min"] for v in vus], [load[v]["rps_max"] - load[v]["rps"] for v in vus]],
             marker="o", color=BLUE, lw=2, ms=6, mec="white", mew=1.0, capsize=3, ecolor=INK, elinewidth=0.8)
for xi, r in zip(x, rps):
    ax2.text(xi, r + 45, f"{r:.0f}", ha="center", fontsize=7, color=INK)
ax2.set_ylim(0, 900)
ax2.set_xlim(40, 1060)
ax2.set_xticks(x)
ax2.set_xlabel("Concurrent virtual users")
ax2.set_ylabel("Requests per second")
ax2.set_title("Throughput (mean, min–max of 3 runs)", color=INK)
fig.tight_layout()
save(fig, "fig_load")

# ---------------------------------------------------------------- clinical (primary cohort)
kp = RES / "clinical/ktas/summary.json"
if kp.exists():
    s = json.loads(kp.read_text())
    M = [("nurse", "Triage nurses (at the time)", AQUA), ("biobert", "Fine-tuned BioBERT", ORANGE),
         ("linear", "TF-IDF + logistic regression", ORANGE), ("rule", "Vital-sign / keyword rule", ORANGE),
         ("fewshot_schema", "LLM: few-shot, schema (deployed)", BLUE), ("zeroshot_schema", "LLM: zero-shot, schema", BLUE),
         ("fewshot_freeform", "LLM: few-shot, free-form", BLUE)]
    M = [m for m in M if m[0] in s["methods"]]
    fig, axes = plt.subplots(1, 2, figsize=(7.2, 2.9), sharey=True)
    for ax, (key, ci, title) in zip(axes, (("accuracy", "accuracy_wilson95", "Accuracy (95% Wilson CI)"),
                                         ("kappa_quadratic", "kappa_quadratic_boot95", "Quadratic-weighted κ (95% bootstrap CI)"))):
        for i, (m, lab, col) in enumerate(M):
            r = s["methods"][m]
            lo, hi = r[ci]
            ax.plot([lo, hi], [i, i], color=col, lw=2.2, solid_capstyle="round")
            ax.plot(r[key], i, "o", color=col, ms=7, mec="white", mew=1.2, zorder=3)
            ax.text(hi + 0.015, i, f"{r[key]:.2f}", va="center", fontsize=7, color=INK)
        ax.set_xlim(0.3, 1.0)
        ax.set_title(title, color=INK)
        ax.grid(axis="y", visible=False)
    axes[0].set_yticks(range(len(M)), [lab for _, lab, _ in M], fontsize=7.5)
    axes[0].invert_yaxis()
    groups = [(AQUA, "Human comparator"), (ORANGE, "Trained / rule baselines"), (BLUE, "MediAgent LLM pipeline")]
    fig.legend([plt.Line2D([], [], color=c, marker="o", lw=2.2, mec="white") for c, _ in groups], [g for _, g in groups],
               loc="upper center", ncol=3, bbox_to_anchor=(0.55, 1.08), fontsize=7.5)
    fig.text(0.99, -0.02, f"Primary cohort: {s['n_test']} expert-triaged emergency-department records (KTAS, public)", ha="right", fontsize=7, color=MUTED)
    fig.tight_layout()
    save(fig, "fig_clinical")

    # confusion matrices, coloured by row share so classes of different size compare
    panels = [("fewshot_schema", "MediAgent LLM (few-shot, schema)"), ("biobert", "Fine-tuned BioBERT"), ("nurse", "Triage nurses at the time")]
    fig, axes = plt.subplots(1, 3, figsize=(7.2, 2.6))
    labels = ["R0", "R1", "R2", "R3"]
    for ax, (key, title) in zip(axes, panels):
        cm = np.array(s["methods"][key]["confusion_matrix_failed_first"])[:, 1:]
        share = cm / cm.sum(axis=1, keepdims=True)
        ax.imshow(share, cmap="Blues", vmin=0, vmax=1)
        for i in range(4):
            for j in range(4):
                ax.text(j, i, cm[i, j], ha="center", va="center", fontsize=7.5, color="white" if share[i, j] > 0.55 else INK)
        ax.set_xticks(range(4), labels)
        ax.set_yticks(range(4), labels)
        ax.grid(False)
        for sp in ax.spines.values():
            sp.set_visible(False)
        ax.set_xlabel("Assigned level")
        ax.set_title(title, color=INK)
        ax.tick_params(length=0)
    axes[0].set_ylabel("Expert reference")
    fig.text(0.99, -0.02, "Cell shade: share of the reference row; numbers: patients", ha="right", fontsize=7, color=MUTED)
    fig.tight_layout()
    save(fig, "fig_confusion")

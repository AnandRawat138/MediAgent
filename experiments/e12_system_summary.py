"""Aggregate every system experiment into one summary file and draw the system figures.
All numbers come from the saved result files."""
import collections
import glob
import json
import statistics as st
from pathlib import Path

import matplotlib
import matplotlib.pyplot as plt

matplotlib.use("Agg")
ROOT = Path(__file__).resolve().parents[1]
RES = ROOT / "results"
FIG = ROOT / "results" / "figures"
FIG.mkdir(parents=True, exist_ok=True)
plt.rcParams.update({"font.family": "serif", "font.size": 9, "axes.spines.top": False, "axes.spines.right": False})

LABEL = {"none": "No lock", "local": "Local lock", "redis": "Redis mutex (5 s lease)", "redis_ttl60": "Redis mutex (60 s lease)",
         "tx": "Single transaction", "cas": "Conditional update", "unique": "Unique index", "redis_cas": "Redis + conditional update"}
ORDER = [("none", 1), ("local", 1), ("none", 4), ("local", 4), ("redis", 4), ("redis_ttl60", 4), ("tx", 4), ("cas", 4), ("unique", 4), ("redis_cas", 4)]

runs = collections.defaultdict(list)
for f in glob.glob(str(RES / "concurrency" / "*__r*.json")):
    r = json.loads(Path(f).read_text())
    runs[(r["workload"], r["mode"], r["workers"])].append(r)

conc = {}
for workload in ("listing", "hot"):
    for mode, w in ORDER:
        v = runs.get((workload, mode, w))
        if not v:
            continue
        c = [x["db"]["conflicting_confirmations"] for x in v]
        conc[f"{workload}|{mode}|{w}"] = {
            "workload": workload, "mode": mode, "processes": w, "reps": len(v), "conflicts": c, "conflicts_mean": st.mean(c),
            "conflicts_min": min(c), "conflicts_max": max(c), "confirmed_mean": st.mean(x["db"]["confirmed"] for x in v),
            "beds_double_booked_mean": st.mean(x["db"]["beds_double_booked"] for x in v),
            "unresolved_total": sum(x["db"]["holds_unresolved"] for x in v), "server_errors_total": sum(x["server_errors"] for x in v),
            "hold_ms_median_of_medians": st.median(x["hold_ms"]["med"] for x in v if x["hold_ms"]["med"] is not None),
            "hold_ms_p95_median": st.median(x["hold_ms"]["p(95)"] for x in v if x["hold_ms"]["p(95)"] is not None),
            "lock_ms_median": None if v[0]["lock_ms"]["med"] is None else st.median(x["lock_ms"]["med"] for x in v),
            "lock_ms_p95": None if v[0]["lock_ms"]["p(95)"] is None else st.median(x["lock_ms"]["p(95)"] for x in v),
            "wall_s_max": max(x["wall_seconds"] for x in v), "connection_retries_mean": st.mean(x["connection_retries"] for x in v)}

load = {}
for f in sorted(glob.glob(str(RES / "load" / "vus*_r*.json"))):
    name = Path(f).stem
    vus = int(name.split("_")[0][3:])
    m = json.loads(Path(f).read_text())["metrics"]
    load.setdefault(vus, []).append({"reqs": m["http_reqs"]["count"], "rps": m["http_reqs"]["rate"], "med": m["http_req_duration"]["med"],
                                     "p95": m["http_req_duration"]["p(95)"], "p99": m["http_req_duration"]["p(99)"],
                                     "failed": m["http_req_failed"]["value"]})
load_summary = {v: {k: st.mean(r[k] for r in rs) for k in rs[0]} | {"reps": len(rs), "rps_min": min(r["rps"] for r in rs),
                                                                     "rps_max": max(r["rps"] for r in rs)} for v, rs in load.items()}

out = {"concurrency": conc, "load": load_summary,
       "concurrency_host": json.loads((RES / "concurrency" / "host.json").read_text()),
       "load_config": json.loads((RES / "load" / "config.json").read_text()),
       "recovery": json.loads((RES / "recovery" / "summary.json").read_text()),
       "events": json.loads((RES / "events" / "summary.json").read_text()),
       "security": json.loads((RES / "security" / "summary.json").read_text())}
(RES / "system_summary.json").write_text(json.dumps(out, indent=2, default=str))

# Figure: conflicting confirmations per condition, both workloads.
fig, axes = plt.subplots(1, 2, figsize=(7.0, 3.0), sharey=True)
for ax, workload, title in zip(axes, ("listing", "hot"), ("Listing workload (546 free beds)", "Hot-spot workload (20 beds)")):
    keys = [(m, w) for m, w in ORDER if f"{workload}|{m}|{w}" in conc]
    vals = [conc[f"{workload}|{m}|{w}"] for m, w in keys]
    y = range(len(keys))
    ax.barh(list(y), [v["conflicts_mean"] for v in vals], color=["#b3261e" if v["conflicts_max"] > 0 else "#0b6e74" for v in vals])
    for i, v in enumerate(vals):
        ax.plot([v["conflicts_min"], v["conflicts_max"]], [i, i], color="black", lw=0.8)
        ax.text(max(v["conflicts_max"], 1) + 3, i, f"{v['conflicts_mean']:.0f}", va="center", fontsize=7)
    ax.set_yticks(list(y))
    ax.set_yticklabels([f"{LABEL[m]}, {w} process{'es' if w > 1 else ''}" for m, w in keys], fontsize=7)
    ax.set_title(title, fontsize=8)
    ax.set_xlim(0, 215)
axes[0].invert_yaxis()
fig.supxlabel("Conflicting confirmations per run (bar: mean; line: range over 5 runs)", fontsize=8)
fig.tight_layout()
fig.savefig(FIG / "fig_conflicts.pdf")
fig.savefig(FIG / "fig_conflicts.png", dpi=300)

# Figure: load test latency percentiles and throughput.
vus = sorted(load_summary)
fig, (ax, ax2) = plt.subplots(1, 2, figsize=(7.0, 2.5))
for key, lab, mk in (("med", "Median", "o"), ("p95", "95th percentile", "s"), ("p99", "99th percentile", "^")):
    ax.plot(vus, [load_summary[v][key] for v in vus], marker=mk, label=lab)
ax.set_xlabel("Concurrent virtual users")
ax.set_ylabel("Response time (ms, log scale)")
ax.set_yscale("log")
ax.set_xticks(vus)
ax.legend(fontsize=7, frameon=False)
ax2.errorbar(vus, [load_summary[v]["rps"] for v in vus],
             yerr=[[load_summary[v]["rps"] - load_summary[v]["rps_min"] for v in vus], [load_summary[v]["rps_max"] - load_summary[v]["rps"] for v in vus]],
             marker="o", color="#0b6e74", capsize=3)
ax2.set_ylim(0, 900)
ax2.set_xticks(vus)
ax2.set_xlabel("Concurrent virtual users")
ax2.set_ylabel("Throughput (requests/s)")
fig.tight_layout()
fig.savefig(FIG / "fig_load.pdf")
fig.savefig(FIG / "fig_load.png", dpi=300)
print(json.dumps({k: {kk: vv for kk, vv in v.items() if kk in ("conflicts", "hold_ms_median_of_medians", "lock_ms_median", "server_errors_total", "unresolved_total")}
                  for k, v in conc.items()}, indent=0)[:3000])
print(json.dumps(load_summary, indent=1))

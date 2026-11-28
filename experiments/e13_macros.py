"""Write every number the paper reports as a LaTeX macro, straight from the result files.
The manuscript never contains a typed-in result; missing results print as a red marker."""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RES = ROOT / "results"
OUT = ROOT / "paper" / "results_macros.tex"
OUT.parent.mkdir(exist_ok=True)
macros = {}


def put(name, value, fmt="{:,}"):
    assert name.isalpha(), name
    macros[name] = fmt.format(value) if value is not None else None


def load(path):
    p = RES / path
    return json.loads(p.read_text()) if p.exists() else None


def pct(x, d=1):
    return f"{100 * x:.{d}f}\\%"


# ---------- data
kt = json.loads((ROOT / "data/processed/ktas/manifest.json").read_text())
iu = json.loads((ROOT / "data/processed/manifest.json").read_text())
put("KtasN", kt["n"]); put("KtasLocal", kt["sites"]["local"]); put("KtasRegional", kt["sites"]["regional"])
for split in ("train", "dev", "test"):
    put(f"Ktas{split.title()}N", kt["splits"][split]["n"])
    put(f"Iu{split.title()}N", iu["splits"][split]["n"])
for k, word in zip(range(4), ("Zero", "One", "Two", "Three")):
    put(f"KtasTestR{word}", kt["splits"]["test"][f"R{k}"])
put("KtasSpoMissing", kt["missing_values"]["Saturation"])
put("IuRaw", iu["n_raw"]); put("IuCohort", iu["n_cohort"]); put("IuNoText", iu["excluded_no_text"])
put("IuNoIndex", iu["excluded_no_usable_indexing"]); put("IuDup", iu["excluded_duplicate_text"])

# ---------- clinical
WORD = {"rule": "Rule", "linear": "Linear", "biobert": "Bert", "zeroshot_schema": "Zero", "fewshot_freeform": "Free",
        "fewshot_schema": "Few", "nurse": "Nurse"}
for cohort, path in (("Ktas", "clinical/ktas/summary.json"), ("Iu", "clinical/summary.json")):
    s = load(path)
    if not s:
        continue
    put(f"{cohort}EvalN", s["n_test"])
    for k, word in zip(range(4), ("Zero", "One", "Two", "Three")):
        put(f"{cohort}EvalR{word}", s["class_counts"][f"R{k}"])
    for method, m in s["methods"].items():
        put(cohort + WORD[method] + "HighHit", round(m["per_class"]["R3"]["recall"] * s["class_counts"]["R3"]))
        p = cohort + WORD[method]
        put(p + "Acc", m["accuracy"], "{:.3f}")
        put(p + "AccLo", m["accuracy_wilson95"][0], "{:.3f}"); put(p + "AccHi", m["accuracy_wilson95"][1], "{:.3f}")
        put(p + "Correct", m["correct"])
        put(p + "MacroP", m["macro_precision"], "{:.3f}"); put(p + "MacroR", m["macro_recall"], "{:.3f}")
        put(p + "MacroF", m["macro_f1"], "{:.3f}"); put(p + "WF", m["weighted_f1"], "{:.3f}")
        put(p + "Kappa", m["kappa_quadratic"], "{:.3f}")
        put(p + "KappaLo", m["kappa_quadratic_boot95"][0], "{:.3f}"); put(p + "KappaHi", m["kappa_quadratic_boot95"][1], "{:.3f}")
        put(p + "Under", m["under_triage"]); put(p + "Over", m["over_triage"]); put(p + "NonAdj", m["non_adjacent_errors"])
        put(p + "HighMiss", m["r3_missed_as_r0_r1"]); put(p + "Failed", m["n_failed"])
        put(p + "HighRecall", m["per_class"]["R3"]["recall"], "{:.3f}")
        if "latency_s_median" in m:
            put(p + "Latency", m["latency_s_median"], "{:.1f}"); put(p + "Retries", m["reports_needing_retry"])
        b = m["abnormal_binary"]
        put(p + "Sens", b["sensitivity"], "{:.3f}"); put(p + "Spec", b["specificity"], "{:.3f}")
    for pair, t in s["paired"].items():
        other = pair.split("_vs_")[1]
        p = cohort + "P" + WORD[other]
        macros[p] = f"{t['p_value']:.3f}" if t["p_value"] >= 0.001 else "$<$0.001"
        put(p + "A", t["a_only_correct"]); put(p + "B", t["b_only_correct"])
    if "by_site" in s:
        for site, rows in s["by_site"].items():
            for method, m in rows.items():
                p = cohort + site.title() + WORD[method]
                put(p + "Acc", m["accuracy"], "{:.3f}"); put(p + "Kappa", m["kappa_quadratic"], "{:.3f}"); put(p + "N", m["n"])
    if "biobert_runs" in s:
        r = s["biobert_runs"]
        accs = r["test_accuracy_per_seed"]
        put(cohort + "BertAccMin", min(accs), "{:.3f}"); put(cohort + "BertAccMax", max(accs), "{:.3f}")
        put(cohort + "BertTrunc", r["test_reports_truncated"])
ocr = load("clinical/ocr_summary.json")
if ocr:
    for v, word in (("digital", "Digital"), ("scan", "Scan"), ("degraded", "Degraded")):
        put("Ocr" + word + "N", ocr[v]["n"]); put("Ocr" + word + "Routed", ocr[v]["routed_to_ocr"])
        macros["Ocr" + word + "Cer"] = pct(ocr[v]["cer_mean"], 2)
        macros["Ocr" + word + "CerHi"] = pct(ocr[v]["cer_p95"], 2)
        put("Ocr" + word + "Acc", ocr[v]["accuracy"], "{:.3f}")
        macros["Ocr" + word + "Same"] = pct(ocr[v]["same_prediction_as_digital"], 0)

# ---------- system
sys_ = load("system_summary.json")
c = sys_["concurrency"]
NAME = {"none": "None", "local": "Local", "redis": "Redis", "redis_ttl60": "RedisLong", "tx": "Tx", "cas": "Cas", "unique": "Unique", "redis_cas": "RedisCas"}
for key, v in c.items():
    wl, mode, w = key.split("|")
    p = ("List" if wl == "listing" else "Hot") + NAME[mode] + ("One" if w == "1" else "Four")
    put(p + "Mean", v["conflicts_mean"], "{:.0f}"); put(p + "Min", v["conflicts_min"]); put(p + "Max", v["conflicts_max"])
    put(p + "Confirmed", v["confirmed_mean"], "{:.0f}"); put(p + "Hold", v["hold_ms_median_of_medians"], "{:,.0f}")
    put(p + "HoldHi", v["hold_ms_p95_median"], "{:,.0f}")
    if v["lock_ms_median"] is not None:
        put(p + "Lock", v["lock_ms_median"], "{:.1f}"); put(p + "LockHi", v["lock_ms_p95"], "{:.1f}")
    put(p + "Errors", v["server_errors_total"]); put(p + "Unresolved", v["unresolved_total"])
h = sys_["concurrency_host"]
put("PoolHospitals", h["pool_hospitals"]); put("PoolBeds", h["pool_free_beds"]); put("HotBeds", h["hot_beds"]); put("Patients", h["patients"])
macros["HostCpu"] = h["cpu"].replace("with Radeon Graphics", "").strip(); put("HostCores", int(h["cores"])); put("HostThreads", int(h["threads"]))
macros["HostRam"] = h["ram_gb"]
for vus, v in sys_["load"].items():
    p = "Load" + {"100": "Low", "500": "Mid", "1000": "High"}[str(vus)]
    put(p + "Rps", v["rps"], "{:.0f}"); put(p + "RpsLo", v["rps_min"], "{:.0f}"); put(p + "RpsHi", v["rps_max"], "{:.0f}")
    put(p + "Med", v["med"], "{:,.0f}" if v["med"] >= 10 else "{:.1f}"); put(p + "Pninefive", v["p95"], "{:,.0f}"); put(p + "Pninenine", v["p99"], "{:,.0f}")
    macros[p + "Err"] = f"{100 * v['failed']:.2f}\\%"
    put(p + "Reqs", v["reqs"], "{:,.0f}")
r = sys_["recovery"]
a = r["abandoned"]
put("RecBeds", a["n_beds"]); put("RecRecovered", a["beds_recovered"]); put("RecTtl", a["ttl_s"])
put("RecDelayMed", a["delay_after_expiry_s_median"], "{:.2f}"); put("RecDelayMax", a["delay_after_expiry_s_max"], "{:.2f}")
put("RecEarly", a["released_before_expiry"]); put("RecStale", a["stale_confirm_status"].get("409", 0)); put("RecRelocked", a["relocked"])
x = r["expiry_race"]
put("RaceN", x["n"]); put("RaceOk", x["confirm_200"]); put("RaceRejected", x["confirm_409"])
put("RaceBad", x["inconsistent_confirmed"] + x["inconsistent_expired"] + x.get("unresolved", 0))
red = [f for f in r["redis_failure"] if f["mode"] == "redis"]
rc = [f for f in r["redis_failure"] if f["mode"] == "redis_cas"]
put("OutageRedisMin", min(f["conflicting_confirmations"] for f in red)); put("OutageRedisMax", max(f["conflicting_confirmations"] for f in red))
put("OutageCasMax", max(f["conflicting_confirmations"] for f in rc)); put("OutageReps", len(rc))
e = sys_["events"]
cfg = {c_["name"]: c_ for c_ in e["configs"]}
for name, p in (("memory_1w", "EvMemOne"), ("memory_4w", "EvMemFour"), ("outbox_redis_4w", "EvOutbox")):
    c_ = cfg[name]
    put(p + "WsBed", c_["ws_received"]["bed"]); put(p + "WsRx", c_["ws_received"]["rx_sourced"])
    put(p + "Notif", c_["notifications"]); put(p + "Orders", c_["sourcing_orders"])
    put(p + "BedMed", c_["consumer_latency_ms"]["BED_LOCKED->notifications"]["median"], "{:,.0f}")
    put(p + "BedHi", c_["consumer_latency_ms"]["BED_LOCKED->notifications"]["p95"], "{:,.0f}")
    put(p + "EndMed", c_["e2e_ms"]["bed"]["median"], "{:,.0f}")
put("EvRunsBed", cfg["memory_1w"]["runs"]["bed"]); put("EvRunsRx", cfg["memory_1w"]["runs"]["rx"])
direct = [c_ for c_ in e["crash"] if c_["durability"] == "direct"]
outbox = [c_ for c_ in e["crash"] if c_["durability"] == "outbox"]
put("CrashDirectLost", sum(c_["lost"] for c_ in direct)); put("CrashDirectCommitted", sum(c_["holds_committed"] for c_ in direct))
put("CrashDirectRunsLost", sum(c_["lost"] > 0 for c_ in direct))
for name_, runs_ in (("Direct", direct), ("Outbox", outbox)):
    put(f"Crash{name_}Min", min(c_["holds_committed"] for c_ in runs_))
    put(f"Crash{name_}Max", max(c_["holds_committed"] for c_ in runs_))
put("CrashOutboxLost", sum(c_["lost"] for c_ in outbox)); put("CrashOutboxCommitted", sum(c_["holds_committed"] for c_ in outbox))
put("CrashOutboxDup", sum(c_["duplicate_receipts"] for c_ in outbox)); put("CrashReps", len(outbox))
f = e["fault_isolation"]
put("FaultN", f["n"]); put("FaultFailures", f["consumer_failures_recorded"]); put("FaultOrders", f["sourcing_orders"])
s = sys_["security"]
g = s["groups"]
for grp, p in (("cross_tenant", "SecCross"), ("rbac", "SecRbac"), ("patient_records", "SecPatient"), ("authentication", "SecAuth"), ("indirect", "SecIndirect")):
    put(p + "N", g[grp]["attempts"]); put(p + "Pass", g[grp]["passed"])
    ctrl = g.get(grp + "_control")
    if ctrl:
        put(p + "CtrlN", ctrl["attempts"]); put(p + "CtrlPass", ctrl["passed"])
put("SecOps", len(s["cross_tenant_ops"])); put("SecPairs", s["n_pairs"]); put("SecRoutes", s["coverage"]["routes_total"])
put("SecTested", s["coverage"]["routes_tested"]); put("SecExempt", len(s["coverage"]["exempt"])); put("SecAudited", s["denials_audited"])
put("SecUntested", len(s["coverage"]["untested"]))

# Results that are still being produced print as a red marker instead of breaking the build.
PENDING = ["IuEvalN"] + [f"Iu{m}{f}" for m in ("Few", "Zero", "Bert", "Rule") for f in
                         ("Acc", "AccLo", "AccHi", "Kappa", "KappaLo", "KappaHi", "MacroF", "Sens", "Spec", "Failed")]
PENDING += ["IuPBert", "IuPRule", "IuPZero"]
PENDING += [f"Ocr{v}{f}" for v in ("Digital", "Scan", "Degraded") for f in ("N", "Routed", "Cer", "CerHi", "Acc", "Same")]
for name in PENDING:
    macros.setdefault(name, None)

lines = ["% Generated by experiments/e13_macros.py from results/. Do not edit by hand."]
for k, v in sorted(macros.items()):
    shown = v if v is not None else "{" + chr(92) + "color{red}??}"
    lines.append(f"\\newcommand{{\\{k}}}{{{shown}}}")
OUT.write_text("\n".join(lines) + "\n", encoding="utf8")
print(len(macros), "macros;", sum(v is None for v in macros.values()), "missing")

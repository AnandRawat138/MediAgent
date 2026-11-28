"""Concurrent reservation experiment, driven by k6 over the real HTTP API.

Each of 1,000 virtual patients runs the protocol once: lock, then confirm. Two workloads:
  listing: choose a hospital in proportion to its reported free beds, list free beds, take a random
           one, and on 409 refresh and retry (up to 5 tries), as a real client would.
  hot:     every patient targets one of 20 beds at a single hospital, with no retry (worst case).
Conflicts are counted afterwards from the database, not from client responses.
"""
import argparse
import json
import random
import sqlite3
import subprocess
import time
from pathlib import Path

from harness import PORT, ROOT, RUNS, ensure_template, host_info, system

OUT = ROOT / "results" / "concurrency"
OUT.mkdir(parents=True, exist_ok=True)
K6 = next((ROOT / "tools/k6").rglob("k6.exe"))
N_PATIENTS, HOT_BEDS, TARGET_FREE = 1000, 20, 500
CONDITIONS = [  # (lock mode, workers)
    ("none", 1), ("local", 1), ("none", 4), ("local", 4), ("redis", 4),
    ("tx", 4), ("cas", 4), ("unique", 4), ("redis_cas", 4), ("redis_ttl60", 4),
]
# redis_ttl60 is the plain Redis mutex with a 60 s lease in place of 5 s. It tests whether conflicts
# under the plain mutex come from the lease expiring while the critical section is still running.
EXTRA_ENV = {"redis_ttl60": {"MUTEX_TTL_MS": 60000, "MUTEX_WAIT_S": 120}}
REAL_MODE = {"redis_ttl60": "redis"}


def choose_pool(manifest: dict) -> list[dict]:
    """Real hospitals, in file order, until their reported free beds reach the target."""
    out, total = [], 0
    for t in manifest["tenants"]:
        if t["free_beds"] > 0:
            out.append(t)
            total += t["free_beds"]
            if total >= TARGET_FREE:
                break
    return out


def make_fixture(manifest, workload, rep, workers=4) -> Path:
    rng = random.Random(1000 * rep + 7)
    pool = choose_pool(manifest)
    hot = max(manifest["tenants"], key=lambda t: t["free_beds"])
    patients = rng.sample(manifest["patients"], N_PATIENTS)
    path = RUNS / "conc_fixture.json"
    path.write_text(json.dumps({
        "bases": [f"http://127.0.0.1:{PORT + i}" for i in range(workers)], "workload": workload, "patients": [manifest["tokens"][str(p)] for p in patients],
        "pool": {"total": sum(t["free_beds"] for t in pool), "tenants": [{"id": t["id"], "free": t["free_beds"]} for t in pool]},
        "hot_beds": list(range(hot["first_free_bed"], hot["first_free_bed"] + HOT_BEDS)),
    }))
    return path


def verify(db: Path) -> dict:
    con = sqlite3.connect(db)
    try:
        q = lambda s: con.execute(s).fetchone()[0]  # noqa: E731
        confirmed = q("SELECT COUNT(*) FROM bookings WHERE status='CONFIRMED'")
        beds = q("SELECT COUNT(DISTINCT bed_id) FROM bookings WHERE status='CONFIRMED'")
        return {"confirmed": confirmed, "distinct_beds_confirmed": beds, "conflicting_confirmations": confirmed - beds,
                "beds_double_booked": q("SELECT COUNT(*) FROM (SELECT bed_id FROM bookings WHERE status='CONFIRMED' GROUP BY bed_id HAVING COUNT(*)>1)"),
                "holds_unresolved": q("SELECT COUNT(*) FROM bookings WHERE status='TEMPORARILY_LOCKED'"),
                "distinct_beds_active": q("SELECT COUNT(DISTINCT bed_id) FROM bookings WHERE status IN ('CONFIRMED','TEMPORARILY_LOCKED')")}
    finally:
        con.close()


def metric(m, name, key):
    return m.get(name, {}).get(key)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--reps", type=int, default=5)
    ap.add_argument("--only", default="")
    a = ap.parse_args()
    manifest = ensure_template()
    pool = choose_pool(manifest)
    (OUT / "host.json").write_text(json.dumps({**host_info(), "pool_hospitals": len(pool), "pool_free_beds": sum(t["free_beds"] for t in pool),
                                               "hot_beds": HOT_BEDS, "patients": N_PATIENTS}, indent=2))
    for workload in ("listing", "hot"):
        for mode, workers in CONDITIONS:
            cond = f"{workload}__{mode}__w{workers}"
            if a.only and a.only not in cond:
                continue
            for rep in range(1, a.reps + 1):
                path = OUT / f"{cond}__r{rep}.json"
                if path.exists():
                    continue
                fixture = make_fixture(manifest, workload, rep, workers)
                k6_out = RUNS / "conc_k6.json"
                k6_out.unlink(missing_ok=True)
                with system(f"conc_{cond}_{rep}", workers=workers, LOCK_MODE=REAL_MODE.get(mode, mode), EVENT_DURABILITY="outbox", EVENT_FANOUT="memory", **EXTRA_ENV.get(mode, {})) as db:
                    start = time.perf_counter()
                    subprocess.run([str(K6), "run", "--quiet", "--summary-export", str(k6_out), "-e", f"FIXTURE={fixture}",
                                    str(ROOT / "experiments/conc.js")], capture_output=True, text=True, check=False)
                    wall = time.perf_counter() - start
                    time.sleep(1)
                    d = verify(db)
                m = json.loads(k6_out.read_text())["metrics"]
                rec = {"mode": mode, "workers": workers, "workload": workload, "rep": rep, "wall_seconds": wall, "db": d,
                       "holds_taken": metric(m, "holds_taken", "count") or 0, "confirms_ok": metric(m, "confirms_ok", "count") or 0,
                       "lost_race": metric(m, "lost_race", "count") or 0, "no_beds": metric(m, "no_beds", "count") or 0,
                       "server_errors": metric(m, "server_errors", "count") or 0, "connection_retries": metric(m, "connection_retries", "count") or 0, "http_failed_rate": metric(m, "http_req_failed", "value"),
                       "http_reqs": metric(m, "http_reqs", "count"),
                       "hold_ms": {k: metric(m, "hold_latency_ms", k) for k in ("med", "p(95)", "p(99)")},
                       "confirm_ms": {k: metric(m, "confirm_latency_ms", k) for k in ("med", "p(95)")},
                       "protocol_ms": {k: metric(m, "protocol_latency_ms", k) for k in ("med", "p(95)", "p(99)")},
                       "lock_ms": {k: metric(m, "lock_acquire_ms", k) for k in ("med", "p(95)", "p(99)")},
                       "http_ms": {k: metric(m, "http_req_duration", k) for k in ("med", "p(95)", "p(99)")}}
                path.write_text(json.dumps(rec, indent=1))
                print(cond, rep, d, "holds", rec["holds_taken"], "conf", rec["confirms_ok"], "lost", rec["lost_race"], "nobeds", rec["no_beds"],
                      "err", rec["server_errors"], "retries", rec["connection_retries"], "hold_med", rec["hold_ms"]["med"], "lock_med", rec["lock_ms"]["med"], f"{wall:.1f}s", flush=True)


if __name__ == "__main__":
    main()

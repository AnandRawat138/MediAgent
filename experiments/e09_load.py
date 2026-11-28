"""k6 load test on the real server, three repetitions per load level, fresh database each time."""
import json
import random
import subprocess
from pathlib import Path

from harness import PORT, ROOT, RUNS, ensure_template, host_info, system

OUT = ROOT / "results" / "load"
OUT.mkdir(parents=True, exist_ok=True)
K6 = next((ROOT / "tools/k6").rglob("k6.exe"))
VUS = (100, 500, 1000)
REPS, DURATION, THINK = 3, "60s", "0.1"

manifest = ensure_template()
rng = random.Random(42)
fixture = RUNS / "load_fixture.json"
tenants = [t for t in manifest["tenants"] if t["free_beds"] > 0]
fixture.write_text(json.dumps({
    "bases": [f"http://127.0.0.1:{PORT + i}" for i in range(4)],
    "patients": [{"id": p, "token": manifest["tokens"][str(p)]} for p in manifest["patients"]],
    "tenants": [{"id": t["id"], "staff_token": manifest["tokens"][str(t["staff"][0])]} for t in tenants],
}))
(OUT / "host.json").write_text(json.dumps(host_info(), indent=2))
config = {"reps": REPS, "duration": DURATION, "think_mean_s": THINK, "server_processes": 4, "lock_mode": "redis_cas", "llm": "off",
          "hospitals": len(tenants), "patients": len(manifest["patients"]), "free_beds": manifest["n_free_beds"],
          "client_and_server_on_same_host": True}
(OUT / "config.json").write_text(json.dumps(config, indent=2))

for vus in VUS:
    for rep in range(1, REPS + 1):
        path = OUT / f"vus{vus}_r{rep}.json"
        if path.exists():
            continue
        with system(f"load_{vus}_{rep}", workers=4, LOCK_MODE="redis_cas", EVENT_DURABILITY="outbox", EVENT_FANOUT="redis",
                    CLEANUP_INTERVAL_SECONDS=30):
            subprocess.run([str(K6), "run", "--quiet", "--summary-export", str(path), "-e", f"FIXTURE={fixture}", "-e", f"VUS={vus}",
                            "-e", f"DURATION={DURATION}", "-e", f"THINK={THINK}", str(ROOT / "experiments/load.js")],
                           capture_output=True, text=True, check=False)
        m = json.loads(path.read_text())["metrics"]
        d = m["http_req_duration"]
        print(vus, rep, "reqs", m["http_reqs"]["count"], "rps", round(m["http_reqs"]["rate"], 1), "med", round(d["med"], 1),
              "p95", round(d["p(95)"], 1), "p99", round(d["p(99)"], 1), "failed", m["http_req_failed"]["value"], flush=True)

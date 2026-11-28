"""Cross-module workflows and event delivery.

Workflows, driven through the real API with a WebSocket client listening as the patient:
  bed: POST lock -> BED_LOCKED -> notification over WebSocket
  rx:  POST prescription -> PRESCRIPTION_CREATED -> medicine sourcing -> MEDICINE_SOURCED -> notification

Configurations: in-memory bus, one worker (the design with no durability); in-memory bus with
four workers (shows what a process-local bus cannot do); durable outbox with Redis fan-out, four workers.
Latency is measured at the consumer (publish to receipt) and end to end at the client.
Also: fault isolation, and whether committed events survive a server crash.
"""
import asyncio
import json
import random
import sqlite3
import statistics
import subprocess
import time

import httpx
import websockets

import harness
from harness import RUNS, ROOT, ensure_template, flush_redis, kill_tree, start_redis, start_server, fresh_db, system, u

OUT = ROOT / "results" / "events"
OUT.mkdir(parents=True, exist_ok=True)
manifest = ensure_template()
TOK = manifest["tokens"]
care = {}
for p, t in manifest["care"]:
    care.setdefault(t, []).append(p)
tenants = [t for t in manifest["tenants"] if t["free_beds"] >= 20 and t["id"] in care]
BED_RUNS, RX_RUNS = 500, 200


def H(u):
    return {"Authorization": f"Bearer {TOK[str(u)]}"}


def pct(v, q):
    return float(statistics.quantiles(v, n=100, method="inclusive")[q - 1]) if len(v) > 1 else (float(v[0]) if v else None)


class Listener:
    """One socket per patient. Reconnecting several times spreads sockets across workers."""
    def __init__(self):
        self.received = {}
        self.tasks = []

    async def connect(self, user):
        ws = await websockets.connect(f"{random.choice(harness.active_bases).replace('http', 'ws')}/api/ws?token={TOK[str(user)]}", open_timeout=30)
        self.tasks.append(asyncio.create_task(self._pump(ws, user)))
        return ws

    async def _pump(self, ws, user):
        try:
            async for raw in ws:
                m = json.loads(raw)
                self.received.setdefault((user, m["type"]), []).append(time.time())
        except Exception:
            pass


async def bed_run(c, listener, tenant, offset, patient, rec):
    start = time.time()
    r = await c.post(u("/api/bookings/lock"), json={"bed_id": tenant["first_free_bed"] + offset}, headers=H(patient))
    rec["bed"].append({"patient": patient, "start": start, "status": r.status_code})


async def rx_run(c, listener, tenant, patient, rec):
    start = time.time()
    r = await c.post(u("/api/prescriptions"), json={"patient_id": patient, "medication": tenant["drug"]}, headers=H(tenant["doctors"][0]))
    rec["rx"].append({"patient": patient, "start": start, "status": r.status_code, "tenant": tenant["id"]})


async def drive(listener_wait=8.0) -> dict:
    rng = random.Random(42)
    rec = {"bed": [], "rx": []}
    # Distinct patients so each client-side receipt maps to exactly one run.
    bed_patients = rng.sample(manifest["patients"], BED_RUNS)
    rx_pool = [(t, p) for t in tenants for p in care[t["id"]]]
    used, rx_pairs = set(bed_patients), []
    for t, p in rng.sample(rx_pool, len(rx_pool)):
        if p not in used:
            used.add(p)
            rx_pairs.append((t, p))
        if len(rx_pairs) == RX_RUNS:
            break
    listener = Listener()
    sockets = []
    for u in bed_patients + [p for _, p in rx_pairs]:
        sockets.append(await listener.connect(u))
    await asyncio.sleep(1)
    per = {t["id"]: 0 for t in tenants}
    async with httpx.AsyncClient(timeout=60, limits=httpx.Limits(max_connections=20)) as c:
        sem = asyncio.Semaphore(20)

        async def guarded(coro):
            async with sem:
                await coro

        jobs = []
        for p in bed_patients:
            t = tenants[rng.randrange(len(tenants))]
            while per[t["id"]] >= t["free_beds"]:
                t = tenants[rng.randrange(len(tenants))]
            jobs.append(guarded(bed_run(c, listener, t, per[t["id"]], p, rec)))
            per[t["id"]] += 1
        jobs += [guarded(rx_run(c, listener, t, p, rec)) for t, p in rx_pairs]
        rng.shuffle(jobs)
        await asyncio.gather(*jobs)
    await asyncio.sleep(listener_wait)
    for s in sockets:
        await s.close()
    for t in listener.tasks:
        t.cancel()
    e2e = {"bed": [], "rx_created": [], "rx_sourced": []}
    for run in rec["bed"]:
        got = listener.received.get((run["patient"], "BED_LOCKED"))
        if got:
            e2e["bed"].append((got[0] - run["start"]) * 1000)
    for run in rec["rx"]:
        got = listener.received.get((run["patient"], "PRESCRIPTION_CREATED"))
        if got:
            e2e["rx_created"].append((got[0] - run["start"]) * 1000)
        got = listener.received.get((run["patient"], "MEDICINE_SOURCED"))
        if got:
            e2e["rx_sourced"].append((got[0] - run["start"]) * 1000)
    return {"http_ok": {"bed": sum(r["status"] == 201 for r in rec["bed"]), "rx": sum(r["status"] == 201 for r in rec["rx"])},
            "runs": {"bed": len(rec["bed"]), "rx": len(rec["rx"])},
            "ws_received": {k: len(v) for k, v in e2e.items()},
            "e2e_ms": {k: {"median": pct(v, 50), "p95": pct(v, 95)} for k, v in e2e.items()}}


def consumer_stats(db) -> dict:
    con = sqlite3.connect(db)
    out = {}
    rows = con.execute("SELECT event_type, consumer, (received_ts-published_ts)*1000 FROM consumer_receipts").fetchall()
    groups = {}
    for et, consumer, ms in rows:
        groups.setdefault(f"{et}->{consumer}", []).append(ms)
    out["consumer_latency_ms"] = {k: {"n": len(v), "median": pct(v, 50), "p95": pct(v, 95)} for k, v in groups.items()}
    out["receipts"] = len(rows)
    out["failures"] = con.execute("SELECT COUNT(*) FROM consumer_failures").fetchone()[0]
    out["notifications"] = con.execute("SELECT COUNT(*) FROM notifications").fetchone()[0]
    out["sourcing_orders"] = con.execute("SELECT COUNT(*) FROM sourcing_orders").fetchone()[0]
    out["sourcing_reserved"] = con.execute("SELECT COUNT(*) FROM sourcing_orders WHERE status='RESERVED'").fetchone()[0]
    out["prescriptions"] = con.execute("SELECT COUNT(*) FROM prescriptions").fetchone()[0]
    out["holds"] = con.execute("SELECT COUNT(*) FROM bookings").fetchone()[0]
    out["outbox_rows"] = con.execute("SELECT COUNT(*) FROM outbox_events").fetchone()[0]
    out["outbox_undelivered"] = con.execute("SELECT COUNT(*) FROM outbox_events WHERE delivered_ts IS NULL").fetchone()[0]
    con.close()
    return out


async def run_config(name, workers, durability, fanout):
    with system(f"ev_{name}", workers=workers, keep_db=False, LOCK_MODE="redis_cas", EVENT_DURABILITY=durability, EVENT_FANOUT=fanout,
                RECORD_EVENT_RECEIPTS=1) as db:
        drv = await drive()
        await asyncio.sleep(1)
        stats = consumer_stats(db)
    return {"name": name, "workers": workers, "durability": durability, "fanout": fanout, **drv, **stats}


async def fault_isolation():
    """The notification consumer always fails. The state change and other consumers must be unaffected."""
    t = tenants[0]
    with system("ev_fault", workers=1, LOCK_MODE="redis_cas", EVENT_DURABILITY="outbox", EVENT_FANOUT="memory", FAULT_CONSUMER="notifications") as db:
        async with httpx.AsyncClient(timeout=60) as c:
            codes = {"lock": 0, "confirm": 0, "rx": 0}
            for i, p in enumerate(care[t["id"]][:10]):
                r = await c.post(u("/api/bookings/lock"), json={"bed_id": t["first_free_bed"] + i}, headers=H(p))
                codes["lock"] += r.status_code == 201
                codes["confirm"] += (await c.post(u(f"/api/bookings/{r.json()['id']}/confirm"), headers=H(p))).status_code == 200
                codes["rx"] += (await c.post(u("/api/prescriptions"), json={"patient_id": p, "medication": t["drug"]}, headers=H(t["doctors"][0]))).status_code == 201
            await asyncio.sleep(4)
        stats = consumer_stats(db)
    return {"http_success": codes, "consumer_failures_recorded": stats["failures"], "sourcing_orders": stats["sourcing_orders"], "notifications": stats["notifications"],
            "n": len(care[t['id']][:10])}


async def crash_recovery(durability: str, rep: int):
    """Burst of holds; every server process is killed abruptly mid-burst; the server restarts on the same
    database. Compare holds committed in the database with hold events that reached a consumer."""
    t = max(tenants, key=lambda x: x["free_beds"])
    name = f"ev_crash_{durability}_{rep}"
    db = fresh_db(name)
    rd = start_redis()
    flush_redis()
    env = dict(LOCK_MODE="redis_cas", EVENT_DURABILITY=durability, EVENT_FANOUT="memory", CLAIM_TIMEOUT_SECONDS=2)
    server = start_server(db, 1, log_name=name, **env)
    rng = random.Random(rep)
    patients = rng.sample(manifest["patients"], min(300, t["free_beds"]))
    errors = 0
    async with httpx.AsyncClient(timeout=20, limits=httpx.Limits(max_connections=50)) as c:
        async def one(i, p):
            nonlocal errors
            try:
                await c.post(u("/api/bookings/lock"), json={"bed_id": t["first_free_bed"] + i}, headers=H(p))
            except Exception:
                errors += 1
        tasks = [asyncio.create_task(one(i, p)) for i, p in enumerate(patients)]
        await asyncio.sleep(0.7)
        kill_tree(server)
        await asyncio.gather(*tasks)
    con = sqlite3.connect(db)
    committed = con.execute("SELECT COUNT(*) FROM bookings").fetchone()[0]
    receipts_at_crash = con.execute("SELECT COUNT(*) FROM consumer_receipts WHERE event_type='BED_LOCKED'").fetchone()[0]
    con.close()
    server = start_server(db, 1, log_name=name + "_restart", **env)
    await asyncio.sleep(10)
    kill_tree(server)
    kill_tree(rd)
    con = sqlite3.connect(db)
    delivered = con.execute("SELECT COUNT(DISTINCT event_id) FROM consumer_receipts WHERE event_type='BED_LOCKED'").fetchone()[0]
    dup = con.execute("SELECT COUNT(*)-COUNT(DISTINCT event_id) FROM consumer_receipts WHERE event_type='BED_LOCKED'").fetchone()[0]
    con.close()
    for suffix in ("", "-wal", "-shm"):
        try:
            (RUNS / f"{name}.db{suffix}").unlink(missing_ok=True)
        except PermissionError:
            pass
    return {"durability": durability, "rep": rep, "holds_committed": committed, "delivered_before_crash": receipts_at_crash,
            "delivered_after_restart": delivered, "lost": committed - delivered, "duplicate_receipts": dup, "client_errors_at_crash": errors}


async def main():
    out = {"configs": [], "crash": []}
    for cfg in (("memory_1w", 1, "direct", "memory"), ("memory_4w", 4, "direct", "memory"), ("outbox_redis_4w", 4, "outbox", "redis")):
        r = await run_config(*cfg)
        out["configs"].append(r)
        print(json.dumps(r, default=str), flush=True)
    out["fault_isolation"] = await fault_isolation()
    print(out["fault_isolation"], flush=True)
    for d in ("direct", "outbox"):
        for rep in range(1, 6):
            r = await crash_recovery(d, rep)
            out["crash"].append(r)
            print(r, flush=True)
    (OUT / "summary.json").write_text(json.dumps(out, indent=2, default=str))


if __name__ == "__main__":
    asyncio.run(main())

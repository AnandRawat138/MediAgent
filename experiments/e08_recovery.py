"""Liveness and failure behaviour of Lock--Confirm.

A. Abandoned holds: holds nobody confirms must expire and the beds must become bookable again.
B. Stale confirmation: a client whose hold expired must not be able to confirm.
C. Lock-service failure: Redis is killed mid-burst. Measures what each mode does then.
"""
import asyncio
import json
import random
import sqlite3
import subprocess
import time
from datetime import datetime
from pathlib import Path

import httpx

from harness import ROOT, ensure_template, system, u as url

OUT = ROOT / "results" / "recovery"
OUT.mkdir(parents=True, exist_ok=True)
manifest = ensure_template()
TOK = manifest["tokens"]
hospital = max(manifest["tenants"], key=lambda t: t["free_beds"])
BEDS = list(range(hospital["first_free_bed"], hospital["first_free_bed"] + min(200, hospital["free_beds"])))


def H(u):
    return {"Authorization": f"Bearer {TOK[str(u)]}"}


def scalar(db: Path, q: str):
    con = sqlite3.connect(db)
    try:
        return con.execute(q).fetchone()[0]
    finally:
        con.close()


def parse_expiry(value: str) -> float:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()


async def abandoned(ttl=15, cleanup=1.0) -> dict:
    """Recovery delay is measured per bed, from the moment its hold expired."""
    out = {"ttl_s": ttl, "cleanup_interval_s": cleanup, "n_beds": len(BEDS)}
    with system("rec_abandon", workers=4, LOCK_MODE="redis_cas", HOLD_TTL_SECONDS=int(ttl), CLEANUP_INTERVAL_SECONDS=cleanup) as db:
        async with httpx.AsyncClient(timeout=60) as c:
            users = manifest["patients"][:len(BEDS)]
            rs = await asyncio.gather(*[c.post(url("/api/bookings/lock"), json={"bed_id": b}, headers=H(p)) for b, p in zip(BEDS, users)])
            out["holds_taken"] = sum(r.status_code == 201 for r in rs)
            holds = [r.json() for r in rs if r.status_code == 201]
            expiry = {h["bed_id"]: parse_expiry(h["expires_at"]) for h in holds}
            early = await c.post(url("/api/bookings/lock"), json={"bed_id": BEDS[0]}, headers=H(users[-1]))
            out["second_lock_during_hold_status"] = early.status_code
            times = {}
            deadline = time.time() + ttl + 60
            while len(times) < len(BEDS) and time.time() < deadline:
                con = sqlite3.connect(db)
                avail = {r[0] for r in con.execute(f"SELECT id FROM beds WHERE status='AVAILABLE' AND id BETWEEN {BEDS[0]} AND {BEDS[-1]}")}
                con.close()
                now = time.time()
                for b in avail:
                    times.setdefault(b, now)
                await asyncio.sleep(0.05)
            out["beds_recovered"] = len(times)
            delays = sorted(times[b] - expiry[b] for b in times)
            out["delay_after_expiry_s_min"], out["delay_after_expiry_s_median"], out["delay_after_expiry_s_max"] = delays[0], delays[len(delays) // 2], delays[-1]
            out["released_before_expiry"] = sum(d < 0 for d in delays)
            stale = await asyncio.gather(*[c.post(url(f"/api/bookings/{h['id']}/confirm"), headers=H(p)) for h, p in zip(holds, users)])
            out["stale_confirm_status"] = {str(k): sum(r.status_code == k for r in stale) for k in {r.status_code for r in stale}}
            again = await asyncio.gather(*[c.post(url("/api/bookings/lock"), json={"bed_id": b}, headers=H(p))
                                           for b, p in zip(BEDS, manifest["patients"][len(BEDS):2 * len(BEDS)])])
            out["relocked"] = sum(r.status_code == 201 for r in again)
            await asyncio.sleep(0.5)
            out["confirmed_rows"] = scalar(db, "SELECT COUNT(*) FROM bookings WHERE status='CONFIRMED'")
            out["expired_rows"] = scalar(db, "SELECT COUNT(*) FROM bookings WHERE status='EXPIRED'")
    return out


async def expiry_race(ttl=15, reps=3) -> dict:
    """Each client confirms within 150 ms either side of its own expiry instant, against a sweeper
    running every 200 ms. A hold must end up confirmed or expired, never both, and the bed must agree."""
    total = {"n": 0, "confirm_200": 0, "confirm_409": 0, "db_confirmed": 0, "db_expired": 0, "inconsistent_confirmed": 0, "inconsistent_expired": 0,
             "ok_after_expiry": 0, "reps": reps}
    for rep in range(reps):
        with system(f"rec_race_{rep}", workers=4, LOCK_MODE="redis_cas", HOLD_TTL_SECONDS=ttl, CLEANUP_INTERVAL_SECONDS=0.2) as db:
            async with httpx.AsyncClient(timeout=60) as c:
                users = manifest["patients"][:len(BEDS)]
                rs = await asyncio.gather(*[c.post(url("/api/bookings/lock"), json={"bed_id": b}, headers=H(p)) for b, p in zip(BEDS, users)])
                pairs = [(r.json(), p) for r, p in zip(rs, users) if r.status_code == 201]
                rng = random.Random(rep)

                async def confirm(hold, p):
                    target = parse_expiry(hold["expires_at"]) + rng.uniform(-0.15, 0.15)
                    await asyncio.sleep(max(0, target - time.time()))
                    sent = time.time()
                    return await c.post(url(f"/api/bookings/{hold['id']}/confirm"), headers=H(p)), sent, parse_expiry(hold["expires_at"])

                res = await asyncio.gather(*[confirm(h, p) for h, p in pairs])
                await asyncio.sleep(3)
            con = sqlite3.connect(db)
            q = lambda s: con.execute(s).fetchone()[0]  # noqa: E731
            total["n"] += len(pairs)
            total["confirm_200"] += sum(r.status_code == 200 for r, _, _ in res)
            total["confirm_409"] += sum(r.status_code == 409 for r, _, _ in res)
            total["db_confirmed"] += q("SELECT COUNT(*) FROM bookings WHERE status='CONFIRMED'")
            total["db_expired"] += q("SELECT COUNT(*) FROM bookings WHERE status='EXPIRED'")
            total["inconsistent_confirmed"] += q("SELECT COUNT(*) FROM bookings b JOIN beds d ON d.id=b.bed_id WHERE b.status='CONFIRMED' AND d.status!='CONFIRMED'")
            total["inconsistent_expired"] += q("SELECT COUNT(*) FROM bookings b JOIN beds d ON d.id=b.bed_id WHERE b.status='EXPIRED' AND d.status='CONFIRMED'")
            total["unresolved"] = total.get("unresolved", 0) + q("SELECT COUNT(*) FROM bookings WHERE status='TEMPORARILY_LOCKED'")
            con.close()
    return total


async def redis_failure(mode: str, rep: int) -> dict:
    """1,000 requests for 100 beds. Redis is killed after about a third of the burst has started."""
    with system(f"rec_fail_{mode}_{rep}", workers=4, LOCK_MODE=mode, EVENT_FANOUT="memory") as db:
        rng = random.Random(rep)
        beds = BEDS[:100]
        users = rng.sample(manifest["patients"], 1000)
        codes = {}
        backends = {}

        async def one(c, u):
            r = await c.post(url("/api/bookings/lock"), json={"bed_id": rng.choice(beds)}, headers=H(u))
            codes[r.status_code] = codes.get(r.status_code, 0) + 1
            if r.status_code == 201:
                b = r.json()
                backends[b["lock_backend"]] = backends.get(b["lock_backend"], 0) + 1
                await c.post(url(f"/api/bookings/{b['id']}/confirm"), headers=H(u))

        async with httpx.AsyncClient(timeout=120, limits=httpx.Limits(max_connections=200)) as c:
            first = [asyncio.create_task(one(c, u)) for u in users[:300]]
            await asyncio.sleep(0.05)
            subprocess.run(["taskkill", "/F", "/IM", "redis-server.exe"], capture_output=True)
            await asyncio.gather(*first, *[one(c, u) for u in users[300:]])
        await asyncio.sleep(1)
        conf = scalar(db, "SELECT COUNT(*) FROM bookings WHERE status='CONFIRMED'")
        distinct = scalar(db, "SELECT COUNT(DISTINCT bed_id) FROM bookings WHERE status='CONFIRMED'")
    return {"mode": mode, "rep": rep, "status": {str(k): v for k, v in codes.items()}, "lock_backends": backends, "confirmed": conf,
            "distinct_beds": distinct, "conflicting_confirmations": conf - distinct}


async def main():
    path = OUT / "summary.json"
    result = json.loads(path.read_text()) if path.exists() else {"redis_failure": []}
    result["hospital"] = hospital["name"]
    result["abandoned"] = await abandoned()
    result["expiry_race"] = await expiry_race()
    if not result["redis_failure"]:
        for mode in ("redis", "redis_cas"):
            for rep in range(1, 4):
                result["redis_failure"].append(await redis_failure(mode, rep))
    path.write_text(json.dumps(result, indent=2))
    print(json.dumps(result, indent=1))


asyncio.run(main())

"""Seed a database from real public data.

Real: hospital identities and bed counts (HHS), drug catalogue (FDA NDC), report text (IU).
Not real, by necessity: accounts (no public dataset of hospital staff or patients exists, and
none should), stock quantities and insurance policies. These are generated test values.
"""
import argparse
import csv
import json
import os
import random
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
RAW = ROOT / "data" / "raw"
PASSWORD = "Mediagent-test-1"


def load_hospitals() -> list[dict]:
    """A bed is free if the capacity report counts it as neither used nor suppressed."""
    out = []
    for r in csv.DictReader((RAW / "hhs_hospital_capacity_in.csv").open(encoding="utf8")):
        try:
            total, used = float(r["total_beds_7_day_avg"]), float(r["inpatient_beds_used_7_day_avg"])
        except ValueError:
            continue
        if total <= 0 or used < 0 or total < used:
            continue  # HHS suppresses small values as negative numbers
        out.append({**r, "total": round(total), "free": round(total - used)})
    return out


def seed(n_patients: int, inventory_per_tenant: int, reports: int, seed_value: int = 42) -> dict:
    os.environ.setdefault("MEDIAGENT_BCRYPT_ROUNDS", "12")
    from sqlalchemy import insert

    from mediagent import db as dbm
    from mediagent.main import init_db
    from mediagent.modules.booking.models import Bed, Ward
    from mediagent.modules.core.models import CareRelationship, Tenant, User
    from mediagent.modules.medicine.models import InventoryItem
    from mediagent.modules.reports.models import MedicalReport
    from mediagent.security import hash_password, make_token

    init_db()
    rng = random.Random(seed_value)
    hospitals = load_hospitals()
    drugs = json.loads((RAW / "fda_ndc_rx.json").read_text())
    hashed = hash_password(PASSWORD)  # one hash: these are test accounts, and bcrypt is slow
    manifest = {"tenants": [], "patients": [], "system_admin": None}
    with dbm.engine.begin() as conn:
        tenants = [{"id": i + 1, "name": h["hospital_name"].title(), "ccn": h["ccn"] or h["hospital_pk"],
                    "city": h["city"].title(), "state": h["state"], "settings": {}} for i, h in enumerate(hospitals)]
        conn.execute(insert(Tenant), tenants)
        users, wards, beds, items = [], [], [], []
        user_id, bed_id = 0, 0

        def add_user(email, name, role, tenant_id):
            nonlocal user_id
            user_id += 1
            users.append({"id": user_id, "email": email, "password_hash": hashed, "full_name": name, "role": role, "tenant_id": tenant_id})
            return user_id

        manifest["system_admin"] = add_user("sysadmin@test.mediagent", "System Admin", "SYSTEM_ADMIN", None)
        for t, h in zip(tenants, hospitals):
            tid = t["id"]
            wards.append({"id": tid, "tenant_id": tid, "name": "Inpatient"})
            bed_ids = []
            for k in range(h["free"]):
                bed_id += 1
                beds.append({"id": bed_id, "tenant_id": tid, "ward_id": tid, "label": f"F{k + 1}", "status": "AVAILABLE"})
                bed_ids.append(bed_id)
            for k in range(h["total"] - h["free"]):  # occupied at the reporting date
                bed_id += 1
                beds.append({"id": bed_id, "tenant_id": tid, "ward_id": tid, "label": f"O{k + 1}", "status": "OCCUPIED"})
            sample = rng.sample(drugs, min(inventory_per_tenant, len(drugs)))
            seen = set()
            for d in sample:
                if d["ndc"] not in seen:
                    seen.add(d["ndc"])
                    items.append({"tenant_id": tid, **{k: d[k][:290] for k in ("ndc", "generic_name", "brand_name", "dosage_form")},
                                  "strength": d["strength"][:190], "quantity": rng.randint(50, 500)})
            manifest["tenants"].append({
                "id": tid, "name": t["name"], "free_beds": h["free"], "total_beds": h["total"], "first_free_bed": bed_ids[0] if bed_ids else None,
                "admin": add_user(f"admin{tid}@test.mediagent", f"Admin {tid}", "HOSPITAL_ADMIN", tid),
                "doctors": [add_user(f"doctor{tid}.{i}@test.mediagent", f"Doctor {tid}-{i}", "DOCTOR", tid) for i in (1, 2)],
                "staff": [add_user(f"staff{tid}.{i}@test.mediagent", f"Staff {tid}-{i}", "STAFF", tid) for i in (1, 2)],
                "drug": items[-1]["generic_name"],
            })
        patients = [add_user(f"patient{i}@test.mediagent", f"Patient {i}", "PATIENT", None) for i in range(1, n_patients + 1)]
        manifest["patients"] = patients
        conn.execute(insert(User), users)
        conn.execute(insert(Ward), wards)
        for i in range(0, len(beds), 5000):
            conn.execute(insert(Bed), beds[i:i + 5000])
        for i in range(0, len(items), 5000):
            conn.execute(insert(InventoryItem), items[i:i + 5000])
        # Each patient receives care from one or two hospitals, as the model allows.
        rels = set()
        for p in patients:
            for t in rng.sample(tenants, rng.choice((1, 1, 1, 2))):
                rels.add((p, t["id"]))
        conn.execute(insert(CareRelationship), [{"patient_id": p, "tenant_id": t} for p, t in sorted(rels)])
        manifest["care"] = sorted(rels)
        if reports:
            texts = [r["text"] for r in csv.DictReader((ROOT / "data/processed/train.csv").open(encoding="utf8"))]
            rows = [{"patient_id": rng.choice(patients), "tenant_id": None, "uploaded_by": 1, "filename": f"iu_{i}.pdf",
                     "stored_path": "", "status": "UPLOADED", "text": rng.choice(texts), "review_status": "PENDING"}
                    for i in range(reports)]
            conn.execute(insert(MedicalReport), rows)
    tokens = {}
    for u in users:
        tokens[str(u["id"])] = make_token(u["id"], u["role"], u["tenant_id"])
    manifest["tokens"] = tokens
    manifest["n_beds"], manifest["n_free_beds"] = len(beds), sum(h["free"] for h in hospitals)
    manifest["n_hospitals"], manifest["n_inventory"] = len(tenants), len(items)
    return manifest


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--patients", type=int, default=2000)
    ap.add_argument("--inventory", type=int, default=200)
    ap.add_argument("--reports", type=int, default=2000)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    m = seed(a.patients, a.inventory, a.reports)
    Path(a.out).write_text(json.dumps(m))
    print({k: m[k] for k in ("n_hospitals", "n_beds", "n_free_beds", "n_inventory")}, "patients", len(m["patients"]))

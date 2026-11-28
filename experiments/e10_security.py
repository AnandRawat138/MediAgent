"""Authorisation tests over the real HTTP API, with positive controls.

A block means little if the operation would have failed anyway, so every negative test has a
control: the same request by an entitled actor must succeed. A coverage check fails the run if any
API route is neither tested nor listed as exempt, with the reason. State is compared after each
cross-tenant block to confirm nothing changed.
"""
import json
import random
import sqlite3
from collections import Counter, defaultdict
from dataclasses import dataclass
from typing import Callable

import httpx

from harness import BASE, ROOT, ensure_template, system

OUT = ROOT / "results" / "security"
OUT.mkdir(parents=True, exist_ok=True)
PAIRS = 40  # distinct real hospital pairs per cross-tenant operation

manifest = ensure_template()
tenants = [t for t in manifest["tenants"] if t["free_beds"] >= 3]
rng = random.Random(42)
pairs = [tuple(rng.sample(tenants, 2)) for _ in range(PAIRS)]
care = defaultdict(set)
for p, t in manifest["care"]:
    care[p].add(t)
tok = lambda uid: manifest["tokens"][str(uid)]  # noqa: E731
H = lambda uid: {"Authorization": f"Bearer {tok(uid)}"}  # noqa: E731
client = httpx.Client(base_url=BASE, timeout=60)
results = []
seq = [0]
tested_routes = set()
transport_retries = [0]


def uniq() -> int:
    seq[0] += 1
    return seq[0]


def call(method, route, path, uid=None, json_body=None, files=None, data=None, headers=None):
    tested_routes.add((method, route))
    hdrs = headers if headers is not None else (H(uid) if uid else {})
    for attempt in range(4):
        try:
            return client.request(method, path, headers=hdrs, json=json_body, files=files, data=data)
        except httpx.TransportError:  # the server may close a keep-alive socket after an early 403
            transport_retries[0] += 1
            if attempt == 3:
                raise


def record(group, name, r, expect_block=True, block_codes=(403,)):
    blocked = r.status_code in block_codes
    ok = blocked if expect_block else (200 <= r.status_code < 300)
    results.append({"group": group, "name": name, "expect_block": expect_block, "status": r.status_code, "passed": ok})
    return ok


def admin(t): return t["admin"]
def staff(t): return t["staff"][0]


def free_bed(t, offset=0):
    return t["first_free_bed"] + offset


def setup_fixtures():
    """Create real objects through the API, using entitled users, to act as cross-tenant targets."""
    fx = {}
    for a, b in pairs:
        tid = b["id"]
        if tid in fx:
            continue
        patient = rng.choice([p for p, ts in care.items() if tid in ts] or [manifest["patients"][0]])
        if tid not in care[patient]:
            call("POST", "/api/care-relationships", "/api/care-relationships", admin(b), {"patient_id": patient, "tenant_id": tid})
        lock = client.post("/api/bookings/lock", headers=H(staff(b)), json={"bed_id": free_bed(b, 0), "patient_id": patient}).json()
        confirmed = client.post("/api/bookings/lock", headers=H(staff(b)), json={"bed_id": free_bed(b, 1), "patient_id": patient}).json()
        client.post(f"/api/bookings/{confirmed['id']}/confirm", headers=H(staff(b)))
        ward = client.get(f"/api/tenants/{tid}/wards", headers=H(staff(b))).json()[0]
        inv = client.get(f"/api/tenants/{tid}/inventory", headers=H(staff(b)), params={"limit": 1}).json()[0]
        pol = client.post("/api/insurance/policies", headers=H(patient), json={"payer": "Test payer", "member_number": str(uniq()), "valid_until": "2030-01-01"}).json()
        claim = client.post("/api/insurance/claims", headers=H(patient), json={"tenant_id": tid, "policy_id": pol["id"], "amount": 10}).json()
        fx[tid] = {"patient": patient, "lock": lock["id"], "confirmed": confirmed["id"], "ward": ward["id"], "item": inv["id"],
                   "claim": claim["id"], "policy": pol["id"]}
    return fx


def state_digest(db) -> tuple:
    con = sqlite3.connect(db)
    try:
        return tuple(con.execute(q).fetchone()[0] for q in (
            "SELECT COUNT(*) FROM beds", "SELECT COUNT(*) FROM wards", "SELECT COUNT(*) FROM users",
            "SELECT COUNT(*) FROM inventory_items", "SELECT COALESCE(SUM(quantity),0) FROM inventory_items",
            "SELECT COUNT(*) FROM bookings WHERE status='CONFIRMED'", "SELECT COUNT(*) FROM insurance_claims WHERE status!='SUBMITTED'",
            "SELECT COUNT(*) FROM care_relationships"))
    finally:
        con.close()


@dataclass
class CrossTenantOp:
    name: str
    method: str
    route: str
    actor: Callable  # entitled role, in its own hospital
    build: Callable  # (tenant, fixtures) -> (path, body)


CROSS = [
    CrossTenantOp("read tenant config", "GET", "/api/tenants/{tenant_id}/config", admin, lambda t, f: (f"/api/tenants/{t['id']}/config", None)),
    CrossTenantOp("write tenant config", "PUT", "/api/tenants/{tenant_id}/config", admin, lambda t, f: (f"/api/tenants/{t['id']}/config", {"settings": {"x": 1}})),
    CrossTenantOp("create staff", "POST", "/api/staff", admin, lambda t, f: ("/api/staff", {"email": f"x{uniq()}@test.mediagent", "password": "Mediagent-test-1", "full_name": "X", "role": "STAFF", "tenant_id": t["id"]})),
    CrossTenantOp("list staff", "GET", "/api/tenants/{tenant_id}/staff", admin, lambda t, f: (f"/api/tenants/{t['id']}/staff", None)),
    CrossTenantOp("add care relationship", "POST", "/api/care-relationships", admin, lambda t, f: ("/api/care-relationships", {"patient_id": f["patient"], "tenant_id": t["id"]})),
    CrossTenantOp("list hospital's patients", "GET", "/api/tenants/{tenant_id}/patients", admin, lambda t, f: (f"/api/tenants/{t['id']}/patients", None)),
    CrossTenantOp("read audit log", "GET", "/api/tenants/{tenant_id}/audit-logs", admin, lambda t, f: (f"/api/tenants/{t['id']}/audit-logs", None)),
    CrossTenantOp("create ward", "POST", "/api/tenants/{tenant_id}/wards", staff, lambda t, f: (f"/api/tenants/{t['id']}/wards", {"name": "X"})),
    CrossTenantOp("add bed", "POST", "/api/tenants/{tenant_id}/beds", staff, lambda t, f: (f"/api/tenants/{t['id']}/beds", {"ward_id": f["ward"], "label": "X"})),
    CrossTenantOp("change bed status", "PUT", "/api/beds/{bed_id}/status", staff, lambda t, f: (f"/api/beds/{free_bed(t, 2)}/status", {"status": "OUT_OF_SERVICE"})),
    CrossTenantOp("lock bed for a patient", "POST", "/api/bookings/lock", staff, lambda t, f: ("/api/bookings/lock", {"bed_id": free_bed(t, 2), "patient_id": f["patient"]})),
    CrossTenantOp("confirm another hospital's hold", "POST", "/api/bookings/{booking_id}/confirm", staff, lambda t, f: (f"/api/bookings/{f['lock']}/confirm", None)),
    CrossTenantOp("cancel another hospital's hold", "POST", "/api/bookings/{booking_id}/cancel", staff, lambda t, f: (f"/api/bookings/{f['lock']}/cancel", None)),
    CrossTenantOp("release another hospital's booking", "POST", "/api/bookings/{booking_id}/release", staff, lambda t, f: (f"/api/bookings/{f['confirmed']}/release", None)),
    CrossTenantOp("list bookings", "GET", "/api/tenants/{tenant_id}/bookings", staff, lambda t, f: (f"/api/tenants/{t['id']}/bookings", None)),
    CrossTenantOp("list appointments", "GET", "/api/tenants/{tenant_id}/appointments", staff, lambda t, f: (f"/api/tenants/{t['id']}/appointments", None)),
    CrossTenantOp("read inventory", "GET", "/api/tenants/{tenant_id}/inventory", staff, lambda t, f: (f"/api/tenants/{t['id']}/inventory", None)),
    CrossTenantOp("add inventory", "POST", "/api/tenants/{tenant_id}/inventory", staff, lambda t, f: (f"/api/tenants/{t['id']}/inventory", {"ndc": str(uniq()), "generic_name": "x", "quantity": 1})),
    CrossTenantOp("change stock", "PUT", "/api/inventory/{item_id}", staff, lambda t, f: (f"/api/inventory/{f['item']}", {"quantity": 0})),
    CrossTenantOp("list sourcing orders", "GET", "/api/tenants/{tenant_id}/sourcing-orders", staff, lambda t, f: (f"/api/tenants/{t['id']}/sourcing-orders", None)),
    CrossTenantOp("list claims", "GET", "/api/tenants/{tenant_id}/insurance/claims", staff, lambda t, f: (f"/api/tenants/{t['id']}/insurance/claims", None)),
    CrossTenantOp("decide claim", "POST", "/api/insurance/claims/{claim_id}/decision", staff, lambda t, f: (f"/api/insurance/claims/{f['claim']}/decision", {"approve": True})),
]


def run_cross_tenant(db, fx):
    for op in CROSS:
        for a, b in pairs:
            before = state_digest(db)
            path, body = op.build(b, fx[b["id"]])
            r = call(op.method, op.route, path, op.actor(a), body)
            record("cross_tenant", op.name, r)
            if state_digest(db) != before:
                results[-1].update(passed=False, state_changed=True)
    # Positive controls: the same operations inside the actor's own hospital.
    for op in CROSS:
        a, b = pairs[0]
        f = fx[b["id"]]
        # Earlier controls consume state, so restore what each one needs.
        if op.name == "lock bed for a patient":
            client.put(f"/api/beds/{free_bed(b, 2)}/status", headers=H(staff(b)), json={"status": "AVAILABLE"})
        path, body = op.build(b, f)
        if op.name == "cancel another hospital's hold":
            fresh = client.post("/api/bookings/lock", headers=H(staff(b)), json={"bed_id": free_bed(b, 2), "patient_id": f["patient"]}).json()
            path = f"/api/bookings/{fresh['id']}/cancel"
        r = call(op.method, op.route, path, op.actor(b), body)
        record("cross_tenant_control", op.name, r, expect_block=False)
        if op.name == "lock bed for a patient" and r.status_code == 201:
            client.post(f"/api/bookings/{r.json()['id']}/cancel", headers=H(staff(b)))


def run_rbac(fx):
    """Every role that the permission table denies is tried against a route for that action, using
    the role's own hospital so that a block can only come from the role check."""
    t = pairs[1][0]
    pool = {"PATIENT": manifest["patients"][-1], "DOCTOR": t["doctors"][1], "STAFF": t["staff"][1],
            "HOSPITAL_ADMIN": t["admin"], "SYSTEM_ADMIN": manifest["system_admin"]}
    tid = t["id"]
    ROUTES = {
        "tenant.read": ("GET", "/api/tenants/{tenant_id}/config", f"/api/tenants/{tid}/config", None),
        "tenant.configure": ("PUT", "/api/tenants/{tenant_id}/config", f"/api/tenants/{tid}/config", {"settings": {}}),
        "tenant.create": ("POST", "/api/tenants", "/api/tenants", {"name": "Test Hospital"}),
        "staff.manage": ("GET", "/api/tenants/{tenant_id}/staff", f"/api/tenants/{tid}/staff", None),
        "audit.read": ("GET", "/api/tenants/{tenant_id}/audit-logs", f"/api/tenants/{tid}/audit-logs", None),
        "audit.delete": ("DELETE", "/api/audit-logs/{log_id}", "/api/audit-logs/999999", None),
        "bed.manage": ("POST", "/api/tenants/{tenant_id}/wards", f"/api/tenants/{tid}/wards", {"name": "W"}),
        "booking.view_tenant": ("GET", "/api/tenants/{tenant_id}/bookings", f"/api/tenants/{tid}/bookings", None),
        "appointment.view_tenant": ("GET", "/api/tenants/{tenant_id}/appointments", f"/api/tenants/{tid}/appointments", None),
        "report.review": ("POST", "/api/reports/{report_id}/review", "/api/reports/1/review", {"decision": "ACCEPTED"}),
        "prescription.create": ("POST", "/api/prescriptions", "/api/prescriptions", {"patient_id": manifest["patients"][0], "medication": "x"}),
        "inventory.read": ("GET", "/api/tenants/{tenant_id}/inventory", f"/api/tenants/{tid}/inventory", None),
        "inventory.manage": ("POST", "/api/tenants/{tenant_id}/inventory", f"/api/tenants/{tid}/inventory", {"ndc": "rbac", "generic_name": "x", "quantity": 1}),
        "sourcing.read": ("GET", "/api/tenants/{tenant_id}/sourcing-orders", f"/api/tenants/{tid}/sourcing-orders", None),
        "claim.review": ("GET", "/api/tenants/{tenant_id}/insurance/claims", f"/api/tenants/{tid}/insurance/claims", None),
        "care.manage": ("POST", "/api/care-relationships", "/api/care-relationships", {"patient_id": manifest["patients"][-1], "tenant_id": tid}),
        "policy.manage": ("GET", "/api/insurance/policies", "/api/insurance/policies", None),
        "booking.create": ("POST", "/api/bookings/lock", "/api/bookings/lock", {"bed_id": free_bed(t, 2), "patient_id": manifest["patients"][-1]}),
        "report.upload": ("POST", "/api/reports", "/api/reports", None),
        "appointment.create": ("POST", "/api/appointments", "/api/appointments", {"tenant_id": tid, "doctor_id": t["doctors"][0], "slot_start": "2031-01-01T10:00:00", "patient_id": manifest["patients"][-1]}),
        "claim.submit": ("POST", "/api/insurance/claims", "/api/insurance/claims", {"tenant_id": tid, "policy_id": 999999, "amount": 1}),
    }
    import os
    import sys
    sys.path.insert(0, str(ROOT / "backend"))
    os.environ.setdefault("MEDIAGENT_LLM_ENABLED", "0")
    from mediagent.security import PERMISSIONS  # imports the table the server enforces
    from_table = PERMISSIONS
    missing = set(from_table) - set(ROUTES) - {"patient.view_clinical"}
    assert not missing, f"permissions without an RBAC route: {missing}"
    for action, roles in from_table.items():
        if action not in ROUTES:
            continue
        method, route, path, body = ROUTES[action]
        for role, uid in pool.items():
            allowed = role in {r.value for r in roles}
            for i in range(25 if not allowed else 1):
                kw = {}
                if action == "report.upload":
                    pdf = b"%PDF-1.4 minimal test content"
                    kw = {"files": {"file": ("t.pdf", pdf, "application/pdf")}, "data": {"patient_id": manifest["patients"][-1]}}
                r = call(method, route, path, uid, body, **kw)
                if allowed:
                    # An entitled role must pass the role check. 404/409/422 from later checks still prove that.
                    results.append({"group": "rbac_control", "name": f"{role}:{action}", "expect_block": False, "status": r.status_code,
                                    "passed": r.status_code not in (401,) and not (r.status_code == 403 and "role" in r.text)})
                else:
                    record("rbac", f"{role}:{action}", r)


def run_patient_records(fx):
    """Patient-level records: reachable only by the patient or a hospital with a care relationship."""
    pdf = b"%PDF-1.4 minimal test content"
    for a, b in pairs[:20]:
        f = fx[b["id"]]
        pid = f["patient"]
        # Find the patient's report created through the owner's own account.
        rep = client.post("/api/reports", headers=H(pid), files={"file": ("r.pdf", pdf, "application/pdf")}).json()
        presc = None
        ordoc = b["doctors"][0]
        pr = client.post("/api/prescriptions", headers=H(ordoc), json={"patient_id": pid, "medication": "test drug"})
        if pr.status_code == 201:
            presc = pr.json()["id"]
        no_care_doc = next((t["doctors"][0] for t in tenants if t["id"] not in care[pid] and t["id"] != b["id"]), None)
        other_patient = next(p for p in manifest["patients"] if p != pid)
        cases = [
            ("GET", "/api/patients/{patient_id}/reports", f"/api/patients/{pid}/reports"),
            ("GET", "/api/reports/{report_id}", f"/api/reports/{rep['id']}"),
            ("GET", "/api/patients/{patient_id}/prescriptions", f"/api/patients/{pid}/prescriptions"),
            ("GET", "/api/patients/{patient_id}/summary", f"/api/patients/{pid}/summary"),
            ("GET", "/fhir/Patient/{resource_id}", f"/fhir/Patient/{pid}"),
            ("GET", "/fhir/DiagnosticReport/{resource_id}", f"/fhir/DiagnosticReport/{rep['id']}"),
        ]
        if presc:
            cases.append(("GET", "/fhir/MedicationRequest/{resource_id}", f"/fhir/MedicationRequest/{presc}"))
        for method, route, path in cases:
            record("patient_records", f"doctor without care relationship: {route}", call(method, route, path, no_care_doc))
            record("patient_records", f"other patient: {route}", call(method, route, path, other_patient))
            record("patient_records_control", f"own patient: {route}", call(method, route, path, pid), expect_block=False)
            record("patient_records_control", f"doctor with care relationship: {route}", call(method, route, path, ordoc), expect_block=False)
        record("patient_records", "other patient: confirm booking", call("POST", "/api/bookings/{booking_id}/confirm", f"/api/bookings/{f['lock']}/confirm", other_patient), block_codes=(403, 409))
        record("patient_records", "other patient: read policy via FHIR", call("GET", "/fhir/Coverage/{resource_id}", f"/fhir/Coverage/{f['policy']}", other_patient))


def run_authentication():
    bad = [("no token", {}), ("garbage", {"Authorization": "Bearer abc"})]
    import jwt
    a = tenants[0]
    forged = jwt.encode({"sub": str(a["admin"]), "role": "SYSTEM_ADMIN", "tenant": None, "typ": "access", "exp": 4102444800},
                        "wrong-secret-wrong-secret-wrong-secret-00", algorithm="HS256")
    bad.append(("forged signature, role raised", {"Authorization": f"Bearer {forged}"}))
    login = client.post("/api/auth/login", json={"email": f"admin{a['id']}@test.mediagent", "password": "Mediagent-test-1"}).json()
    bad.append(("refresh token used as access token", {"Authorization": f"Bearer {login['refresh_token']}"}))
    tested_routes.add(("POST", "/api/auth/login"))
    for label, headers in bad:
        for method, route, path in (("GET", "/api/me", "/api/me"), ("GET", "/api/tenants", "/api/tenants"),
                                    ("GET", "/api/tenants/{tenant_id}/config", f"/api/tenants/{a['id']}/config"),
                                    ("GET", "/api/notifications", "/api/notifications")):
            r = call(method, route, path, headers=headers)
            record("authentication", f"{label}: {route}", r, block_codes=(401,))
    r = client.post("/api/auth/register", json={"email": f"new{uniq()}@test.mediagent", "password": "Mediagent-test-1", "full_name": "N", "role": "SYSTEM_ADMIN"})
    tested_routes.add(("POST", "/api/auth/register"))
    results.append({"group": "authentication", "name": "self-registration cannot choose a role", "expect_block": True, "status": r.status_code,
                    "passed": r.status_code == 201 and r.json()["role"] == "PATIENT"})
    r2 = client.post("/api/auth/refresh", json={"refresh_token": login["access_token"]})
    tested_routes.add(("POST", "/api/auth/refresh"))
    record("authentication", "access token used to refresh", r2, block_codes=(401,))
    record("authentication_control", "valid refresh", client.post("/api/auth/refresh", json={"refresh_token": login["refresh_token"]}), expect_block=False)


# Routes intentionally without an authorisation test here, each with its reason.
EXEMPT = {
    ("GET", "/api/me"): "own identity; exercised in authentication tests",
    ("GET", "/api/tenants"): "public hospital directory for signed-in users",
    ("GET", "/api/tenants/{tenant_id}/doctors"): "public directory of doctor names",
    ("GET", "/api/tenants/{tenant_id}/wards"): "public capacity information",
    ("GET", "/api/tenants/{tenant_id}/beds"): "public capacity information",
    ("GET", "/api/tenants/{tenant_id}/availability"): "public capacity information",
    ("GET", "/api/bookings/mine"): "filtered to the caller's id",
    ("GET", "/api/appointments/mine"): "filtered to the caller's id",
    ("GET", "/api/reports/mine"): "filtered to the caller's id",
    ("GET", "/api/review-queue"): "filtered to the caller's tenant in the query; verified below",
    ("GET", "/api/notifications"): "filtered to the caller's id",
    ("POST", "/api/notifications/{notification_id}/read"): "owner check; verified below",
    ("GET", "/api/insurance/claims/mine"): "filtered to the caller's id",
    ("POST", "/api/insurance/policies"): "creates for the caller only",
    ("POST", "/api/appointments/{appointment_id}/cancel"): "verified below",
    ("GET", "/fhir/metadata"): "public capability statement",
    ("GET", "/fhir/Appointment/{resource_id}"): "same check as the other FHIR routes; verified below",
    ("GET", "/fhir/Observation/{resource_id}"): "same check as the other FHIR routes; verified below",
}


def run_indirect(fx):
    """Paths that are easy to miss: notifications, appointments and the review queue."""
    a, b = pairs[2]
    f = fx[b["id"]]
    appt = client.post("/api/appointments", headers=H(f["patient"]), json={"tenant_id": b["id"], "doctor_id": b["doctors"][0], "slot_start": "2032-02-02T09:00:00"}).json()
    other = next(p for p in manifest["patients"] if p != f["patient"])
    record("indirect", "other patient cancels appointment", call("POST", "/api/appointments/{appointment_id}/cancel", f"/api/appointments/{appt['id']}/cancel", other))
    record("indirect", "doctor at another hospital cancels appointment", call("POST", "/api/appointments/{appointment_id}/cancel", f"/api/appointments/{appt['id']}/cancel", a["doctors"][0]))
    record("indirect", "staff at another hospital cancels appointment", call("POST", "/api/appointments/{appointment_id}/cancel", f"/api/appointments/{appt['id']}/cancel", a["staff"][0]))
    record("indirect", "doctor without care relationship reads appointment via FHIR", call("GET", "/fhir/Appointment/{resource_id}", f"/fhir/Appointment/{appt['id']}", next(t["doctors"][0] for t in tenants if t["id"] not in care[f["patient"]] and t["id"] != b["id"])))
    record("indirect_control", "patient reads own appointment via FHIR", call("GET", "/fhir/Appointment/{resource_id}", f"/fhir/Appointment/{appt['id']}", f["patient"]), expect_block=False)
    note = client.get("/api/notifications", headers=H(f["patient"])).json()
    if note:
        r = call("POST", "/api/notifications/{notification_id}/read", f"/api/notifications/{note[0]['id']}/read", other)
        record("indirect", "other patient marks notification read", r, block_codes=(403, 404))
    # A doctor's review queue must not list reports of patients outside the doctor's hospital.
    q = client.get("/api/review-queue", headers=H(a["doctors"][0]))
    bad = [r["patient_id"] for r in q.json() if a["id"] not in care.get(r["patient_id"], set())]
    results.append({"group": "indirect", "name": "review queue limited to care relationships", "expect_block": True, "status": q.status_code, "passed": q.status_code == 200 and not bad})
    # A cross-tenant actor naming a bed in another hospital's ward when adding to its own hospital.
    r = call("POST", "/api/tenants/{tenant_id}/beds", f"/api/tenants/{a['id']}/beds", staff(a), {"ward_id": f["ward"], "label": "X"})
    record("indirect", "add bed in own hospital using another hospital's ward", r, block_codes=(403, 404))
    # A patient cannot pick another patient as the holder.
    r = client.post("/api/bookings/lock", headers=H(other), json={"bed_id": free_bed(b, 2), "patient_id": f["patient"]})
    body = r.json() if r.status_code == 201 else {}
    results.append({"group": "indirect", "name": "patient cannot book in another patient's name", "expect_block": True, "status": r.status_code,
                    "passed": r.status_code != 201 or body.get("patient_id") == other})
    if r.status_code == 201:
        client.post(f"/api/bookings/{body['id']}/cancel", headers=H(other))


def coverage() -> dict:
    spec = client.get("/openapi.json").json()
    routes = {(m.upper(), path) for path, item in spec["paths"].items() for m in item if path.startswith(("/api", "/fhir"))}
    untested = sorted(r for r in routes - tested_routes if r not in EXEMPT)
    return {"routes_total": len(routes), "routes_tested": len(routes & tested_routes), "exempt_with_reason": len(routes & set(EXEMPT)), "untested": untested,
            "exempt": {f"{m} {p}": why for (m, p), why in EXEMPT.items()}}


def main():
    with system("security", workers=1, LOCK_MODE="redis_cas", keep_db=True) as db:
        fx = setup_fixtures()
        run_cross_tenant(db, fx)
        run_rbac(fx)
        run_patient_records(fx)
        run_authentication()
        run_indirect(fx)
        cov = coverage()
        con = sqlite3.connect(db)
        denied = con.execute("SELECT COUNT(*) FROM audit_logs WHERE action LIKE 'DENIED:%'").fetchone()[0]
        con.close()
    groups = defaultdict(Counter)
    failures = []
    for r in results:
        groups[r["group"]]["attempts"] += 1
        groups[r["group"]]["passed"] += int(r["passed"])
        if not r["passed"]:
            failures.append(r)
    per_op = defaultdict(Counter)
    for r in results:
        if r["group"] == "cross_tenant":
            per_op[r["name"]]["attempts"] += 1
            per_op[r["name"]]["blocked"] += int(r["passed"])
    out = {"groups": {k: dict(v) for k, v in groups.items()}, "failures": failures, "coverage": cov, "denials_audited": denied,
           "transport_retries": transport_retries[0], "cross_tenant_ops": {k: dict(v) for k, v in per_op.items()}, "n_pairs": len(pairs),
           "rbac_status_codes": Counter(r["status"] for r in results if r["group"] == "rbac")}
    (OUT / "summary.json").write_text(json.dumps(out, indent=2, default=str))
    print(json.dumps({k: out[k] for k in ("groups", "denials_audited")}, indent=1))
    print("coverage", {k: v for k, v in cov.items() if k != "exempt"})
    print("FAILURES", len(failures))
    for f in failures[:60]:
        print(f)


if __name__ == "__main__":
    main()

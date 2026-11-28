"""End-to-end behaviour tests through the FastAPI app, on a temporary database."""
import os
import tempfile
from pathlib import Path

_tmp = tempfile.mkdtemp()
os.environ.update(MEDIAGENT_DB_URL=f"sqlite:///{Path(_tmp, 't.db').as_posix()}", MEDIAGENT_LLM_ENABLED="0",
                  MEDIAGENT_LOCK_MODE="cas", MEDIAGENT_EVENT_FANOUT="memory", MEDIAGENT_BCRYPT_ROUNDS="4",
                  MEDIAGENT_UPLOAD_DIR=str(Path(_tmp, "up")), MEDIAGENT_HOLD_TTL_SECONDS="900", MEDIAGENT_OUTBOX_POLL_SECONDS="0.02")

import time

import fitz
import pytest
from fastapi.testclient import TestClient

from mediagent.db import WriteSession
from mediagent.main import app
from mediagent.modules.booking import service
from mediagent.modules.booking.models import Bed, Booking
from mediagent.modules.core.models import Tenant, User
from mediagent.modules.fhir.routes import build_appointment, build_coverage, build_medication_request, build_observation, build_patient, build_report
from mediagent.modules.reports.pipeline import DocumentError, extract_text, preprocess, validate_upload
from mediagent.security import hash_password, make_token

PW = "Mediagent-test-1"


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c


@pytest.fixture(scope="module")
def world(client):
    db = WriteSession()
    a, b = Tenant(name="Hospital A", settings={}), Tenant(name="Hospital B", settings={})
    db.add_all([a, b])
    db.flush()
    hashed = hash_password(PW)
    users = {}
    for key, role, tenant in [("sys", "SYSTEM_ADMIN", None), ("admin_a", "HOSPITAL_ADMIN", a.id), ("staff_a", "STAFF", a.id), ("doc_a", "DOCTOR", a.id),
                              ("admin_b", "HOSPITAL_ADMIN", b.id), ("staff_b", "STAFF", b.id), ("doc_b", "DOCTOR", b.id),
                              ("p1", "PATIENT", None), ("p2", "PATIENT", None)]:
        u = User(email=f"{key}@t", password_hash=hashed, full_name=key.title() + " Name", role=role, tenant_id=tenant)
        db.add(u)
        db.flush()
        users[key] = u
    db.commit()
    ids = {k: u.id for k, u in users.items()}
    db.close()
    return {"a": a.id, "b": b.id, **ids, "h": {k: {"Authorization": f"Bearer {make_token(u.id, u.role, u.tenant_id)}"} for k, u in users.items()}}


def make_bed(client, w, tenant="a"):
    h = w["h"][f"staff_{tenant}"]
    ward = client.post(f"/api/tenants/{w[tenant]}/wards", headers=h, json={"name": "W"}).json()
    return client.post(f"/api/tenants/{w[tenant]}/beds", headers=h, json={"ward_id": ward["id"], "label": "B"}).json()["id"]


def test_login_and_refresh(client, world):
    r = client.post("/api/auth/login", json={"email": "p1@t", "password": PW})
    assert r.status_code == 200 and r.json()["role"] == "PATIENT"
    assert client.post("/api/auth/login", json={"email": "p1@t", "password": "wrong"}).status_code == 401
    assert client.post("/api/auth/refresh", json={"refresh_token": r.json()["refresh_token"]}).status_code == 200
    assert client.post("/api/auth/refresh", json={"refresh_token": r.json()["access_token"]}).status_code == 401


def test_modules_are_registered(client):
    mods = client.get("/health").json()["modules"]
    assert {"core", "reports", "booking", "medicine", "notifications", "fhir"} <= set(mods)


def test_lock_confirm_happy_path(client, world):
    bed = make_bed(client, world)
    lock = client.post("/api/bookings/lock", headers=world["h"]["p1"], json={"bed_id": bed})
    assert lock.status_code == 201 and lock.json()["status"] == "TEMPORARILY_LOCKED"
    assert client.post("/api/bookings/lock", headers=world["h"]["p2"], json={"bed_id": bed}).status_code == 409
    done = client.post(f"/api/bookings/{lock.json()['id']}/confirm", headers=world["h"]["p1"])
    assert done.status_code == 200 and done.json()["status"] == "CONFIRMED"
    assert client.post(f"/api/bookings/{lock.json()['id']}/confirm", headers=world["h"]["p1"]).status_code == 409


def test_cancel_returns_bed(client, world):
    bed = make_bed(client, world)
    lock = client.post("/api/bookings/lock", headers=world["h"]["p1"], json={"bed_id": bed}).json()
    assert client.post(f"/api/bookings/{lock['id']}/cancel", headers=world["h"]["p2"]).status_code == 403
    assert client.post(f"/api/bookings/{lock['id']}/cancel", headers=world["h"]["p1"]).status_code == 200
    assert client.post("/api/bookings/lock", headers=world["h"]["p2"], json={"bed_id": bed}).status_code == 201


def test_expired_hold_cannot_confirm_and_is_swept(client, world):
    from datetime import timedelta

    from mediagent.db import utcnow
    bed = make_bed(client, world)
    lock = client.post("/api/bookings/lock", headers=world["h"]["p1"], json={"bed_id": bed}).json()
    db = WriteSession()
    db.get(Booking, lock["id"]).expires_at = utcnow() - timedelta(seconds=1)
    db.commit()
    db.close()
    assert client.post(f"/api/bookings/{lock['id']}/confirm", headers=world["h"]["p1"]).status_code == 409
    assert service.sweep_expired() >= 1
    db = WriteSession()
    assert db.get(Bed, bed).status == "AVAILABLE" and db.get(Booking, lock["id"]).status == "EXPIRED"
    db.close()


def test_cross_tenant_blocked_with_control(client, world):
    h = world["h"]
    assert client.get(f"/api/tenants/{world['b']}/inventory", headers=h["staff_a"]).status_code == 403
    assert client.get(f"/api/tenants/{world['a']}/inventory", headers=h["staff_a"]).status_code == 200
    assert client.post("/api/staff", headers=h["admin_a"], json={"email": "x@t", "password": PW, "full_name": "X", "role": "STAFF", "tenant_id": world["b"]}).status_code == 403
    assert client.post("/api/staff", headers=h["admin_b"], json={"email": "x@t", "password": PW, "full_name": "X", "role": "STAFF", "tenant_id": world["b"]}).status_code == 201
    assert client.get(f"/api/tenants/{world['a']}/config", headers=h["sys"]).status_code == 200  # explicit system privilege


def test_rbac(client, world):
    h = world["h"]
    assert client.post("/api/prescriptions", headers=h["p1"], json={"patient_id": world["p1"], "medication": "x"}).status_code == 403
    assert client.delete("/api/audit-logs/1", headers=h["staff_a"]).status_code == 403
    assert client.put(f"/api/tenants/{world['a']}/config", headers=h["doc_a"], json={"settings": {}}).status_code == 403
    assert client.post(f"/api/tenants/{world['a']}/wards", headers=h["p1"], json={"name": "x"}).status_code == 403


def test_patient_records_follow_care_relationship(client, world):
    h = world["h"]
    url = f"/api/patients/{world['p1']}/prescriptions"
    assert client.get(url, headers=h["doc_a"]).status_code == 403
    assert client.post("/api/care-relationships", headers=h["staff_a"], json={"patient_id": world["p1"], "tenant_id": world["a"]}).status_code == 201
    assert client.get(url, headers=h["doc_a"]).status_code == 200
    assert client.get(url, headers=h["doc_b"]).status_code == 403  # another hospital, no relationship
    assert client.post("/api/care-relationships", headers=h["staff_b"], json={"patient_id": world["p1"], "tenant_id": world["b"]}).status_code == 201
    assert client.get(url, headers=h["doc_b"]).status_code == 200  # a patient may be in several hospitals' care
    assert client.get(url, headers=h["p2"]).status_code == 403


def test_prescription_event_sources_medicine_and_notifies(client, world):
    h = world["h"]
    client.post("/api/care-relationships", headers=h["staff_a"], json={"patient_id": world["p2"], "tenant_id": world["a"]})
    item = client.post(f"/api/tenants/{world['a']}/inventory", headers=h["staff_a"], json={"ndc": "1-1", "generic_name": "amoxicillin", "quantity": 1}).json()
    client.post("/api/prescriptions", headers=h["doc_a"], json={"patient_id": world["p2"], "medication": "Amoxicillin"})
    client.post("/api/prescriptions", headers=h["doc_a"], json={"patient_id": world["p2"], "medication": "amoxicillin"})
    deadline = time.time() + 5
    orders = []
    while time.time() < deadline and len(orders) < 2:
        orders = client.get(f"/api/tenants/{world['a']}/sourcing-orders", headers=h["staff_a"]).json()
        time.sleep(0.05)
    assert sorted(o["status"] for o in orders) == ["OUT_OF_STOCK", "RESERVED"]  # stock of one cannot be reserved twice
    rows = client.get(f"/api/tenants/{world['a']}/inventory", headers=h["staff_a"], params={"q": "amox"}).json()
    assert [i for i in rows if i["id"] == item["id"]][0]["quantity"] == 0
    assert any(n["type"] == "MEDICINE_SOURCED" for n in client.get("/api/notifications", headers=h["p2"]).json())


def _pdf(text):
    doc = fitz.open()
    doc.new_page().insert_textbox(fitz.Rect(40, 40, 550, 800), text, fontsize=11)
    out = doc.tobytes()
    doc.close()
    return out


def test_document_validation_and_extraction():
    sample = "FINDINGS: The lungs are clear. No pleural effusion or pneumothorax. IMPRESSION: No acute disease."
    with pytest.raises(DocumentError):
        validate_upload("a.exe", b"MZ")
    with pytest.raises(DocumentError):
        validate_upload("a.pdf", b"not a pdf")
    data = _pdf(sample)
    text, method = extract_text(data, validate_upload("a.pdf", data))
    assert method == "pdf" and "pneumothorax" in preprocess(text)
    with fitz.open(stream=data, filetype="pdf") as doc:
        pix = doc[0].get_pixmap(dpi=200)
    png = pix.tobytes("png")
    text, method = extract_text(png, validate_upload("a.png", png))
    assert method == "ocr" and "pneumothorax" in text.lower()
    scanned = fitz.open()
    scanned.new_page().insert_image(fitz.Rect(0, 0, 595, 842), stream=png)
    scan_bytes = scanned.tobytes()
    scanned.close()
    text, method = extract_text(scan_bytes, ".pdf")
    assert method == "ocr" and "pleural" in text.lower()  # scanned PDFs fall back to OCR


def test_review_workflow_hides_unreviewed_ai_from_patient(client, world):
    from mediagent.modules.reports.models import MedicalReport
    h = world["h"]
    client.post("/api/care-relationships", headers=h["staff_a"], json={"patient_id": world["p1"], "tenant_id": world["a"]})
    db = WriteSession()
    rep = MedicalReport(patient_id=world["p1"], uploaded_by=world["p1"], filename="r.pdf", stored_path="", status="ANALYZED",
                        analysis={"findings": ["opacity"], "summary": "s", "risk_category": "moderate"}, ai_risk=2, model="m")
    db.add(rep)
    db.commit()
    rid = rep.id
    db.close()
    assert "analysis" not in client.get(f"/api/reports/{rid}", headers=h["p1"]).json()
    assert client.get(f"/api/reports/{rid}", headers=h["doc_a"]).json()["ai_risk"] == 2
    assert any(r["id"] == rid for r in client.get("/api/review-queue", headers=h["doc_a"]).json())
    assert client.post(f"/api/reports/{rid}/review", headers=h["doc_a"], json={"decision": "REVISED"}).status_code == 422
    done = client.post(f"/api/reports/{rid}/review", headers=h["doc_a"], json={"decision": "REVISED", "reviewed_risk": 3, "note": "n"})
    assert done.status_code == 200 and done.json()["reviewed_risk"] == 3
    seen = client.get(f"/api/reports/{rid}", headers=h["p1"]).json()
    assert seen["reviewed_risk"] == 3 and seen["analysis"]["summary"] == "s"


def test_appointment_slot_exclusive(client, world):
    h = world["h"]
    body = {"tenant_id": world["a"], "doctor_id": world["doc_a"], "slot_start": "2031-05-01T10:00:00"}
    assert client.post("/api/appointments", headers=h["p1"], json=body).status_code == 201
    assert client.post("/api/appointments", headers=h["p2"], json=body).status_code == 409


def test_insurance_flow(client, world):
    h = world["h"]
    pol = client.post("/api/insurance/policies", headers=h["p1"], json={"payer": "P", "member_number": "1", "valid_until": "2040-01-01"}).json()
    other = client.post("/api/insurance/claims", headers=h["p2"], json={"tenant_id": world["a"], "policy_id": pol["id"], "amount": 5})
    assert other.status_code == 403
    claim = client.post("/api/insurance/claims", headers=h["p1"], json={"tenant_id": world["a"], "policy_id": pol["id"], "amount": 5}).json()
    assert client.post(f"/api/insurance/claims/{claim['id']}/decision", headers=h["staff_b"], json={"approve": True}).status_code == 403
    assert client.post(f"/api/insurance/claims/{claim['id']}/decision", headers=h["staff_a"], json={"approve": True}).json()["status"] == "APPROVED"


def test_fhir_resources_validate(client, world):
    from datetime import date, datetime

    from mediagent.modules.booking.models import Appointment
    from mediagent.modules.medicine.models import InsurancePolicy
    from mediagent.modules.reports.models import MedicalReport, Prescription
    assert client.get("/fhir/metadata").status_code == 200
    build_patient(User(id=1, full_name="Ann Lee"))
    build_patient(User(id=1, full_name="Mononym"))
    r = MedicalReport(id=1, patient_id=1, status="ANALYZED", review_status="ACCEPTED", analysis={"summary": "s"}, ai_risk=1, reviewed_risk=1)
    build_report(r)
    build_observation(r)
    build_medication_request(Prescription(id=1, patient_id=1, doctor_id=2, medication="x", dosage="1", instructions=""))
    build_appointment(Appointment(id=1, patient_id=1, doctor_id=2, slot_start=datetime(2031, 1, 1), status="BOOKED"))
    build_coverage(InsurancePolicy(id=1, patient_id=1, payer="P", member_number="1", valid_until=date(2030, 1, 1)))

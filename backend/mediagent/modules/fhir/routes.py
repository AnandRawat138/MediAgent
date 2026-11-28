"""FHIR R4B read facade over internal models. Every resource is built with and validated by
the fhir.resources models. This is structural validation, not a conformance claim."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from fhir.resources.R4B.appointment import Appointment as FAppointment
from fhir.resources.R4B.capabilitystatement import CapabilityStatement
from fhir.resources.R4B.coverage import Coverage
from fhir.resources.R4B.diagnosticreport import DiagnosticReport
from fhir.resources.R4B.medicationrequest import MedicationRequest
from fhir.resources.R4B.observation import Observation
from fhir.resources.R4B.patient import Patient
from sqlalchemy.orm import Session

from ...db import get_db
from ...security import Principal, Role, current_user
from ..booking.models import Appointment
from ..core.models import User
from ..medicine.models import InsurancePolicy
from ..reports.models import MedicalReport, Prescription
from ..reports.routes import authorize_patient_record

router = APIRouter(tags=["fhir"])
PREFIX = "/fhir"
RISK_TEXT = {0: "R0 routine", 1: "R1 low", 2: "R2 moderate", 3: "R3 high"}


def _out(resource) -> dict:
    import json
    return json.loads(resource.model_dump_json(exclude_none=True))


def _patient_ref(patient_id: int) -> dict:
    return {"reference": f"Patient/{patient_id}"}


def build_patient(user: User) -> Patient:
    parts = user.full_name.split()
    return Patient(id=str(user.id), name=[{"text": user.full_name, "family": parts[-1] if parts else None,
                                           "given": parts[:-1] or None}])


def build_report(r: MedicalReport) -> DiagnosticReport:
    status = {"ANALYZED": "preliminary", "FAILED": "cancelled"}.get(r.status, "registered")
    if r.review_status in ("ACCEPTED", "REVISED"):
        status = "final"
    if r.review_status == "REJECTED":
        status = "entered-in-error"
    return DiagnosticReport(id=str(r.id), status=status, code={"text": "Medical report analysis"},
                            subject=_patient_ref(r.patient_id), conclusion=(r.analysis or {}).get("summary"),
                            result=[{"reference": f"Observation/{r.id}"}] if r.ai_risk is not None else None)


def build_observation(r: MedicalReport) -> Observation:
    risk = r.reviewed_risk if r.reviewed_risk is not None else r.ai_risk
    final = r.review_status in ("ACCEPTED", "REVISED")
    return Observation(id=str(r.id), status="final" if final else "preliminary",
                       code={"text": "Study-defined ordinal risk (not a standardised triage scale)"},
                       subject=_patient_ref(r.patient_id), valueString=RISK_TEXT.get(risk, "unknown"))


def build_medication_request(p: Prescription) -> MedicationRequest:
    return MedicationRequest(id=str(p.id), status="active", intent="order",
                             medicationCodeableConcept={"text": p.medication}, subject=_patient_ref(p.patient_id),
                             requester={"reference": f"Practitioner/{p.doctor_id}"},
                             dosageInstruction=[{"text": f"{p.dosage} {p.instructions}".strip()}] if (p.dosage or p.instructions) else None)


def build_appointment(a: Appointment) -> FAppointment:
    return FAppointment(id=str(a.id), status="booked" if a.status == "BOOKED" else "cancelled",
                        start=a.slot_start.isoformat() + "Z", end=a.slot_start.isoformat() + "Z",
                        participant=[{"actor": _patient_ref(a.patient_id), "status": "accepted"},
                                     {"actor": {"reference": f"Practitioner/{a.doctor_id}"}, "status": "accepted"}])


def build_coverage(c: InsurancePolicy) -> Coverage:
    return Coverage(id=str(c.id), status="active", beneficiary=_patient_ref(c.patient_id),
                    subscriberId=c.member_number, payor=[{"display": c.payer}], period={"end": c.valid_until.isoformat()})


@router.get("/metadata")
def capability() -> dict:
    types = ["Patient", "DiagnosticReport", "Observation", "MedicationRequest", "Appointment", "Coverage"]
    return _out(CapabilityStatement(status="draft", date="2026-11-04", kind="instance", fhirVersion="4.3.0", format=["json"],
                                    rest=[{"mode": "server", "resource": [{"type": t, "interaction": [{"code": "read"}]} for t in types]}]))


def _get(db: Session, model, resource_id: int):
    row = db.get(model, resource_id)
    if row is None:
        raise HTTPException(404, "not found")
    return row


@router.get("/Patient/{resource_id}")
def read_patient(resource_id: int, user: Principal = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    row = _get(db, User, resource_id)
    if row.role != Role.PATIENT.value:
        raise HTTPException(404, "not found")
    authorize_patient_record(db, user, row.id)
    return _out(build_patient(row))


@router.get("/DiagnosticReport/{resource_id}")
def read_report(resource_id: int, user: Principal = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    row = _get(db, MedicalReport, resource_id)
    authorize_patient_record(db, user, row.patient_id)
    return _out(build_report(row))


@router.get("/Observation/{resource_id}")
def read_observation(resource_id: int, user: Principal = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    row = _get(db, MedicalReport, resource_id)
    authorize_patient_record(db, user, row.patient_id)
    if row.ai_risk is None:
        raise HTTPException(404, "not found")
    return _out(build_observation(row))


@router.get("/MedicationRequest/{resource_id}")
def read_medication_request(resource_id: int, user: Principal = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    row = _get(db, Prescription, resource_id)
    authorize_patient_record(db, user, row.patient_id)
    return _out(build_medication_request(row))


@router.get("/Appointment/{resource_id}")
def read_appointment(resource_id: int, user: Principal = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    row = _get(db, Appointment, resource_id)
    authorize_patient_record(db, user, row.patient_id)
    return _out(build_appointment(row))


@router.get("/Coverage/{resource_id}")
def read_coverage(resource_id: int, user: Principal = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    row = _get(db, InsurancePolicy, resource_id)
    authorize_patient_record(db, user, row.patient_id)
    return _out(build_coverage(row))

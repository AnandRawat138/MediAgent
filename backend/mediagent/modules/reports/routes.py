"""AI-assisted clinical-document workflow, clinician review and prescriptions.

Patient-level records are not hospital-owned. A clinician may reach them only when the
clinician's hospital has a care relationship with the patient.
"""
from __future__ import annotations

import json
import logging
import uuid
from concurrent.futures import ThreadPoolExecutor

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from ... import config
from ...db import SessionLocal, WriteSession, get_db, get_write_db, utcnow
from ...events import emit
from ...security import Principal, Role, current_user, require
from ..core.models import CareRelationship, User
from .models import MedicalReport, Prescription
from .pipeline import (AnalysisResult, DocumentError, LLMConfig, ReportAnalyzer, extract_text, preprocess,
                       validate_upload)

router = APIRouter(tags=["reports"])
log = logging.getLogger("mediagent.reports")
_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="report-analysis")  # the local model serves one request at a time
_analyzers: dict[str, ReportAnalyzer] = {}
FEW_SHOT_FILES = {"radiology": "few_shot.json", "triage": "ktas/few_shot.json"}


class ReviewIn(BaseModel):
    decision: str = Field(pattern="^(ACCEPTED|REVISED|REJECTED)$")
    reviewed_risk: int | None = Field(default=None, ge=0, le=3)
    note: str = ""


class PrescriptionIn(BaseModel):
    patient_id: int
    medication: str
    dosage: str = ""
    instructions: str = ""
    report_id: int | None = None


def get_analyzer(document_type: str = "radiology") -> ReportAnalyzer:
    if document_type not in _analyzers:
        path = config.PROCESSED_DIR / FEW_SHOT_FILES[document_type]
        examples = json.loads(path.read_text()) if path.exists() else []
        _analyzers[document_type] = ReportAnalyzer(
            LLMConfig(name="mediagent", model=config.LLM_MODEL, rubric=document_type), examples)
    return _analyzers[document_type]


def has_care_relationship(db: Session, tenant_id: int | None, patient_id: int) -> bool:
    if tenant_id is None:
        return False
    return db.scalar(select(CareRelationship.id).where(CareRelationship.patient_id == patient_id,
                                                       CareRelationship.tenant_id == tenant_id)) is not None


def authorize_patient_record(db: Session, user: Principal, patient_id: int) -> None:
    if user.role == Role.PATIENT and user.id == patient_id:
        return
    if user.role in (Role.DOCTOR, Role.STAFF, Role.HOSPITAL_ADMIN) and has_care_relationship(db, user.tenant_id, patient_id):
        return
    raise HTTPException(403, "no care relationship with this patient")


def _report_json(r: MedicalReport, user: Principal) -> dict:
    out = {"id": r.id, "patient_id": r.patient_id, "filename": r.filename, "status": r.status,
           "review_status": r.review_status, "created_at": r.created_at.isoformat() + "Z", "error": r.error}
    # Unreviewed AI output is shown to clinicians only. Patients see it after review.
    if user.role != Role.PATIENT or r.review_status in ("ACCEPTED", "REVISED"):
        out.update(analysis=r.analysis, ai_risk=r.ai_risk, reviewed_risk=r.reviewed_risk, review_note=r.review_note,
                   model=r.model, extraction_method=r.extraction_method)
    return out


def process_report(report_id: int) -> None:
    """Runs on the analysis worker. Model output is stored as advisory data only; this
    function has no path to bookings, prescriptions or permissions."""
    db = SessionLocal()
    try:
        report = db.get(MedicalReport, report_id)
        path, name = report.stored_path, report.filename
        db.expunge(report)
    finally:
        db.close()
    method, text = None, ""
    try:
        with open(path, "rb") as fh:
            data = fh.read()
        text, method = extract_text(data, validate_upload(name, data))
        text = preprocess(text)
        if len(text) < 40:
            result = AnalysisResult(status="failed", error="no_extractable_text")
        else:
            result = get_analyzer(report.document_type).analyze(text)
    except Exception as exc:  # failures are surfaced, never converted into valid output
        log.exception("report %s failed", report_id)
        result = AnalysisResult(status="failed", error=f"processing_error: {exc}"[:280])
    db = WriteSession()
    try:
        report = db.get(MedicalReport, report_id)
        report.extraction_method, report.text, report.latency_s = method, text, result.latency_s
        report.model = config.LLM_MODEL
        notify = [report.patient_id] + ([report.uploaded_by] if report.uploaded_by != report.patient_id else [])
        if result.status == "ok":
            report.status, report.analysis, report.ai_risk = "ANALYZED", result.analysis, result.risk_ordinal
            emit(db, "REPORT_ANALYZED", {"report_id": report.id, "notify_user_ids": notify,
                                         "message": "Report processed. A clinician will review it."}, tenant_id=report.tenant_id)
        else:
            report.status, report.error = "FAILED", result.error
            emit(db, "REPORT_FAILED", {"report_id": report.id, "notify_user_ids": notify,
                                       "message": "Report could not be processed."}, tenant_id=report.tenant_id)
        db.commit()
    finally:
        db.close()


@router.post("/reports", status_code=202)
def upload_report(file: UploadFile = File(...), patient_id: int | None = Form(None),
                  document_type: str = Form("radiology", pattern="^(radiology|triage)$"),
                  user: Principal = Depends(require("report.upload")), db: Session = Depends(get_write_db)) -> dict:
    data = file.file.read()
    try:
        validate_upload(file.filename or "", data)
    except DocumentError as exc:
        raise HTTPException(422, str(exc)) from exc
    if user.role == Role.PATIENT:
        target = user.id
    else:
        if patient_id is None:
            raise HTTPException(422, "patient_id required")
        target = patient_id
        patient = db.get(User, target)
        if patient is None or patient.role != Role.PATIENT.value:
            raise HTTPException(404, "patient not found")
        authorize_patient_record(db, user, target)
    config.UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    stored = config.UPLOAD_DIR / f"{uuid.uuid4().hex}_{(file.filename or 'report').replace('/', '_')[-100:]}"
    stored.write_bytes(data)
    report = MedicalReport(patient_id=target, tenant_id=user.tenant_id, uploaded_by=user.id, filename=file.filename,
                           stored_path=str(stored), status="UPLOADED", document_type=document_type)
    db.add(report)
    db.commit()
    if config.LLM_ENABLED:
        _pool.submit(process_report, report.id)
    return _report_json(report, user)


@router.get("/reports/mine")
def my_reports(user: Principal = Depends(current_user), db: Session = Depends(get_db)) -> list[dict]:
    rows = db.scalars(select(MedicalReport).where(MedicalReport.patient_id == user.id)
                      .order_by(MedicalReport.id.desc()).limit(100))
    return [_report_json(r, user) for r in rows]


@router.get("/patients/{patient_id}/reports")
def patient_reports(patient_id: int, user: Principal = Depends(current_user), db: Session = Depends(get_db)) -> list[dict]:
    authorize_patient_record(db, user, patient_id)
    rows = db.scalars(select(MedicalReport).where(MedicalReport.patient_id == patient_id)
                      .order_by(MedicalReport.id.desc()).limit(100))
    return [_report_json(r, user) for r in rows]


@router.get("/reports/{report_id}")
def read_report(report_id: int, user: Principal = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    report = db.get(MedicalReport, report_id)
    if report is None:
        raise HTTPException(404, "report not found")
    authorize_patient_record(db, user, report.patient_id)
    return _report_json(report, user)


@router.post("/reports/{report_id}/review")
def review_report(report_id: int, body: ReviewIn, user: Principal = Depends(require("report.review")),
                  db: Session = Depends(get_write_db)) -> dict:
    report = db.get(MedicalReport, report_id)
    if report is None:
        raise HTTPException(404, "report not found")
    authorize_patient_record(db, user, report.patient_id)
    if report.status != "ANALYZED":
        raise HTTPException(409, "report has no analysis to review")
    if body.decision == "REVISED" and body.reviewed_risk is None:
        raise HTTPException(422, "a revision must state the reviewed risk")
    report.review_status, report.reviewed_by, report.review_note = body.decision, user.id, body.note
    report.reviewed_at = utcnow()
    report.reviewed_risk = {"ACCEPTED": report.ai_risk, "REVISED": body.reviewed_risk, "REJECTED": None}[body.decision]
    emit(db, "REPORT_REVIEWED", {"report_id": report.id, "notify_user_ids": [report.patient_id],
                                 "message": "A clinician reviewed your report."}, tenant_id=user.tenant_id)
    db.commit()
    return _report_json(report, user)


@router.get("/review-queue")
def review_queue(user: Principal = Depends(require("report.review")), db: Session = Depends(get_db)) -> list[dict]:
    rows = db.scalars(select(MedicalReport).join(CareRelationship, CareRelationship.patient_id == MedicalReport.patient_id)
                      .where(CareRelationship.tenant_id == user.tenant_id, MedicalReport.status == "ANALYZED",
                             MedicalReport.review_status == "PENDING")
                      .order_by(MedicalReport.ai_risk.desc(), MedicalReport.id).limit(100))
    return [_report_json(r, user) for r in rows]


@router.post("/prescriptions", status_code=201)
def create_prescription(body: PrescriptionIn, user: Principal = Depends(require("prescription.create")),
                        db: Session = Depends(get_write_db)) -> dict:
    authorize_patient_record(db, user, body.patient_id)
    row = Prescription(tenant_id=user.tenant_id, patient_id=body.patient_id, doctor_id=user.id, report_id=body.report_id,
                       medication=body.medication, dosage=body.dosage, instructions=body.instructions)
    db.add(row)
    db.flush()
    emit(db, "PRESCRIPTION_CREATED", {"prescription_id": row.id, "patient_id": row.patient_id, "doctor_id": user.id,
                                      "medication": row.medication, "notify_user_ids": [row.patient_id],
                                      "message": f"New prescription: {row.medication}."}, tenant_id=user.tenant_id)
    db.commit()
    return {"id": row.id, "tenant_id": row.tenant_id, "patient_id": row.patient_id, "medication": row.medication, "dosage": row.dosage}


@router.get("/patients/{patient_id}/prescriptions")
def patient_prescriptions(patient_id: int, user: Principal = Depends(current_user), db: Session = Depends(get_db)) -> list[dict]:
    authorize_patient_record(db, user, patient_id)
    rows = db.scalars(select(Prescription).where(Prescription.patient_id == patient_id).order_by(Prescription.id.desc()).limit(100))
    return [{"id": p.id, "medication": p.medication, "dosage": p.dosage, "instructions": p.instructions,
             "doctor_id": p.doctor_id, "tenant_id": p.tenant_id, "created_at": p.created_at.isoformat() + "Z"} for p in rows]


@router.get("/patients/{patient_id}/summary")
def patient_summary(patient_id: int, user: Principal = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    authorize_patient_record(db, user, patient_id)
    reports = db.scalars(select(MedicalReport).where(MedicalReport.patient_id == patient_id,
                                                     MedicalReport.review_status.in_(("ACCEPTED", "REVISED")))
                         .order_by(MedicalReport.id.desc()).limit(20)).all()
    meds = db.scalars(select(Prescription.medication).where(Prescription.patient_id == patient_id).limit(50)).all()
    return {"patient_id": patient_id, "reviewed_reports": [{"id": r.id, "reviewed_risk": r.reviewed_risk,
                                                           "summary": (r.analysis or {}).get("summary")} for r in reports],
            "medications": list(dict.fromkeys(meds))}

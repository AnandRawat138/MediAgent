"""Hospital resources: wards, beds, Lock--Confirm bookings and appointments."""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ... import config
from ...db import engine, get_db, get_write_db
from ...events import emit
from ...security import Principal, Role, current_user, enforce_tenant, require
from .models import ACTIVE_BOOKING_INDEX_DDL, Appointment, Bed, Booking, Ward
from . import service

router = APIRouter(tags=["booking"])
log = logging.getLogger("mediagent.booking")


class WardIn(BaseModel):
    name: str


class BedIn(BaseModel):
    ward_id: int
    label: str


class BedStatus(BaseModel):
    status: str


class LockIn(BaseModel):
    bed_id: int
    patient_id: int | None = None


class AppointmentIn(BaseModel):
    tenant_id: int
    doctor_id: int
    slot_start: datetime
    patient_id: int | None = None


def _bed_json(b: Bed) -> dict:
    return {"id": b.id, "tenant_id": b.tenant_id, "ward_id": b.ward_id, "label": b.label, "status": b.status}


def _booking_json(b: Booking) -> dict:
    return {"id": b.id, "tenant_id": b.tenant_id, "bed_id": b.bed_id, "patient_id": b.patient_id, "status": b.status,
            "expires_at": b.expires_at.isoformat() + "Z",
            "confirmed_at": b.confirmed_at.isoformat() + "Z" if b.confirmed_at else None}


def _get_booking(db: Session, booking_id: int) -> Booking:
    booking = db.get(Booking, booking_id)
    if booking is None:
        raise HTTPException(404, "booking not found")
    return booking


def _authorize_booking(user: Principal, booking: Booking) -> None:
    """The holder may act on their booking; otherwise staff of the owning hospital."""
    if user.role == Role.PATIENT and booking.patient_id == user.id:
        return
    if user.role == Role.PATIENT or user.role == Role.DOCTOR:
        raise HTTPException(403, "not your booking")
    enforce_tenant(user, booking.tenant_id, "booking")


@router.get("/tenants/{tenant_id}/wards")
def list_wards(tenant_id: int, _: Principal = Depends(current_user), db: Session = Depends(get_db)) -> list[dict]:
    return [{"id": w.id, "name": w.name} for w in db.scalars(select(Ward).where(Ward.tenant_id == tenant_id))]


@router.post("/tenants/{tenant_id}/wards", status_code=201)
def create_ward(tenant_id: int, body: WardIn, user: Principal = Depends(require("bed.manage")),
                db: Session = Depends(get_write_db)) -> dict:
    enforce_tenant(user, tenant_id, "bed.manage")
    ward = Ward(tenant_id=tenant_id, name=body.name)
    db.add(ward)
    db.commit()
    return {"id": ward.id, "name": ward.name}


@router.get("/tenants/{tenant_id}/availability")
def availability(tenant_id: int, _: Principal = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    rows = db.execute(select(Bed.status, func.count()).where(Bed.tenant_id == tenant_id).group_by(Bed.status)).all()
    return {"tenant_id": tenant_id, "counts": {status: n for status, n in rows}}


@router.get("/tenants/{tenant_id}/beds")
def list_beds(tenant_id: int, status: str | None = None, limit: int = 100, _: Principal = Depends(current_user),
              db: Session = Depends(get_db)) -> list[dict]:
    stmt = select(Bed).where(Bed.tenant_id == tenant_id).order_by(Bed.id).limit(min(limit, 500))
    if status:
        stmt = stmt.where(Bed.status == status)
    return [_bed_json(b) for b in db.scalars(stmt)]


@router.post("/tenants/{tenant_id}/beds", status_code=201)
def add_bed(tenant_id: int, body: BedIn, user: Principal = Depends(require("bed.manage")),
            db: Session = Depends(get_write_db)) -> dict:
    enforce_tenant(user, tenant_id, "bed.manage")
    ward = db.get(Ward, body.ward_id)
    if ward is None or ward.tenant_id != tenant_id:
        raise HTTPException(404, "ward not found in this hospital")
    bed = Bed(tenant_id=tenant_id, ward_id=body.ward_id, label=body.label, status="AVAILABLE")
    db.add(bed)
    db.commit()
    return _bed_json(bed)


@router.put("/beds/{bed_id}/status")
def set_bed_status(bed_id: int, body: BedStatus, user: Principal = Depends(require("bed.manage")),
                   db: Session = Depends(get_write_db)) -> dict:
    """Staff may take a free bed out of or back into service; reservation states are not settable."""
    bed = db.get(Bed, bed_id)
    if bed is None:
        raise HTTPException(404, "bed not found")
    enforce_tenant(user, bed.tenant_id, "bed.manage")
    if body.status not in ("AVAILABLE", "OUT_OF_SERVICE") or bed.status not in ("AVAILABLE", "OUT_OF_SERVICE"):
        raise HTTPException(409, "invalid status change")
    bed.status = body.status
    db.commit()
    return _bed_json(bed)


@router.post("/bookings/lock", status_code=201)
def lock_bed(body: LockIn, user: Principal = Depends(require("booking.create")),
             db: Session = Depends(get_db)) -> dict:
    bed = db.get(Bed, body.bed_id)
    if bed is None:
        raise HTTPException(404, "bed not found")
    if user.role == Role.PATIENT:
        patient_id = user.id
    else:
        enforce_tenant(user, bed.tenant_id, "booking.create")
        if body.patient_id is None or not service.patient_exists(db, body.patient_id):
            raise HTTPException(422, "patient_id required")
        patient_id = body.patient_id
    db.close()  # no read transaction stays open across the coordination step
    try:
        result = service.acquire_hold(body.bed_id, patient_id)
    except service.Conflict as exc:
        raise HTTPException(409, "bed not available") from exc
    except service.LockTimeout as exc:
        raise HTTPException(409, "bed is being reserved by another request") from exc
    return {**_booking_json(result.booking), "lock_ms": result.lock_ms, "lock_backend": result.lock_backend}


@router.post("/bookings/{booking_id}/confirm")
def confirm(booking_id: int, user: Principal = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    _authorize_booking(user, _get_booking(db, booking_id))
    db.close()
    try:
        return _booking_json(service.confirm_hold(booking_id))
    except service.Conflict as exc:
        raise HTTPException(409, "hold expired or already resolved") from exc


@router.post("/bookings/{booking_id}/cancel")
def cancel(booking_id: int, user: Principal = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    _authorize_booking(user, _get_booking(db, booking_id))
    db.close()
    try:
        return _booking_json(service.end_booking(booking_id, "TEMPORARILY_LOCKED", "CANCELLED", "BED_HOLD_CANCELLED",
                                                 "Your bed hold was cancelled."))
    except service.Conflict as exc:
        raise HTTPException(409, "booking cannot be cancelled") from exc


@router.post("/bookings/{booking_id}/release")
def release(booking_id: int, user: Principal = Depends(require("bed.manage")), db: Session = Depends(get_db)) -> dict:
    enforce_tenant(user, _get_booking(db, booking_id).tenant_id, "bed.manage")
    db.close()
    try:
        return _booking_json(service.end_booking(booking_id, "CONFIRMED", "RELEASED", "BED_RELEASED",
                                                 "Your bed reservation was released."))
    except service.Conflict as exc:
        raise HTTPException(409, "booking is not confirmed") from exc


@router.get("/bookings/mine")
def my_bookings(user: Principal = Depends(current_user), db: Session = Depends(get_db)) -> list[dict]:
    rows = db.scalars(select(Booking).where(Booking.patient_id == user.id).order_by(Booking.id.desc()).limit(100))
    return [_booking_json(b) for b in rows]


@router.get("/tenants/{tenant_id}/bookings")
def tenant_bookings(tenant_id: int, limit: int = 100, user: Principal = Depends(require("booking.view_tenant")),
                    db: Session = Depends(get_db)) -> list[dict]:
    enforce_tenant(user, tenant_id, "booking.view_tenant")
    rows = db.scalars(select(Booking).where(Booking.tenant_id == tenant_id).order_by(Booking.id.desc()).limit(min(limit, 500)))
    return [_booking_json(b) for b in rows]


def _appointment_json(a: Appointment) -> dict:
    return {"id": a.id, "tenant_id": a.tenant_id, "doctor_id": a.doctor_id, "patient_id": a.patient_id,
            "slot_start": a.slot_start.isoformat(), "status": a.status}


@router.post("/appointments", status_code=201)
def book_appointment(body: AppointmentIn, user: Principal = Depends(require("appointment.create")),
                     db: Session = Depends(get_write_db)) -> dict:
    from ..core.models import User
    doctor = db.get(User, body.doctor_id)
    if doctor is None or doctor.role != Role.DOCTOR.value or doctor.tenant_id != body.tenant_id:
        raise HTTPException(404, "doctor not found in this hospital")
    if user.role == Role.PATIENT:
        patient_id = user.id
    else:
        enforce_tenant(user, body.tenant_id, "appointment.create")
        if body.patient_id is None or not service.patient_exists(db, body.patient_id):
            raise HTTPException(422, "patient_id required")
        patient_id = body.patient_id
    row = Appointment(tenant_id=body.tenant_id, doctor_id=body.doctor_id, patient_id=patient_id,
                      slot_start=body.slot_start.replace(tzinfo=None), status="BOOKED")
    db.add(row)
    try:
        db.flush()
        emit(db, "APPOINTMENT_BOOKED", {"appointment_id": row.id, "notify_user_ids": [patient_id, body.doctor_id],
                                        "message": "Appointment booked."}, tenant_id=body.tenant_id)
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "slot already booked") from exc
    return _appointment_json(row)


@router.get("/appointments/mine")
def my_appointments(user: Principal = Depends(current_user), db: Session = Depends(get_db)) -> list[dict]:
    field = Appointment.doctor_id if user.role == Role.DOCTOR else Appointment.patient_id
    rows = db.scalars(select(Appointment).where(field == user.id).order_by(Appointment.slot_start).limit(100))
    return [_appointment_json(a) for a in rows]


@router.get("/tenants/{tenant_id}/appointments")
def tenant_appointments(tenant_id: int, user: Principal = Depends(require("appointment.view_tenant")),
                        db: Session = Depends(get_db)) -> list[dict]:
    enforce_tenant(user, tenant_id, "appointment.view_tenant")
    rows = db.scalars(select(Appointment).where(Appointment.tenant_id == tenant_id).order_by(Appointment.slot_start).limit(200))
    return [_appointment_json(a) for a in rows]


@router.post("/appointments/{appointment_id}/cancel")
def cancel_appointment(appointment_id: int, user: Principal = Depends(current_user),
                       db: Session = Depends(get_write_db)) -> dict:
    row = db.get(Appointment, appointment_id)
    if row is None:
        raise HTTPException(404, "appointment not found")
    if user.id not in (row.patient_id, row.doctor_id):
        if user.role == Role.PATIENT or user.role == Role.DOCTOR:
            raise HTTPException(403, "not your appointment")
        enforce_tenant(user, row.tenant_id, "appointment")
    row.status = "CANCELLED"
    db.commit()
    return _appointment_json(row)


async def _cleanup_loop() -> None:
    while True:
        await asyncio.sleep(config.CLEANUP_INTERVAL_SECONDS)
        try:
            n = await asyncio.to_thread(service.sweep_expired)
            if n:
                log.info("recovered %d expired holds", n)
        except Exception as exc:  # the next cycle retries
            log.warning("cleanup failed: %s", exc)


def on_startup(_loop):
    if config.LOCK_MODE in ("unique", "redis_cas"):
        with engine.begin() as conn:
            conn.execute(ACTIVE_BOOKING_INDEX_DDL)
    return _cleanup_loop()

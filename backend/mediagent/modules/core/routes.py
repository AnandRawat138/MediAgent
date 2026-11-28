"""Core hospital services: identity, tenants, staff, care relationships, audit."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, field_validator
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ...db import get_db, get_write_db
from ...security import (Principal, Role, current_user, decode_token, enforce_tenant, hash_password,
                         make_token, require, verify_password)
from .models import AuditLog, CareRelationship, Tenant, User

router = APIRouter(tags=["core"])


class Credentials(BaseModel):
    email: str
    password: str


class Registration(Credentials):
    full_name: str

    @field_validator("password")
    @classmethod
    def long_enough(cls, value: str) -> str:
        if len(value) < 8:
            raise ValueError("password must have at least 8 characters")
        return value


class StaffIn(Registration):
    role: Role
    tenant_id: int


class TenantIn(BaseModel):
    name: str
    ccn: str | None = None
    city: str | None = None
    state: str | None = None


class TenantConfig(BaseModel):
    settings: dict


class Refresh(BaseModel):
    refresh_token: str


class CareIn(BaseModel):
    patient_id: int
    tenant_id: int


def _tokens(user: User) -> dict:
    return {"access_token": make_token(user.id, user.role, user.tenant_id),
            "refresh_token": make_token(user.id, user.role, user.tenant_id, "refresh"),
            "role": user.role, "tenant_id": user.tenant_id, "user_id": user.id, "full_name": user.full_name}


@router.post("/auth/register", status_code=201)
def register_patient(body: Registration, db: Session = Depends(get_write_db)) -> dict:
    """Open registration creates patients only; other roles are created by administrators."""
    user = User(email=body.email.lower(), password_hash=hash_password(body.password),
                full_name=body.full_name, role=Role.PATIENT.value, tenant_id=None)
    db.add(user)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "email already registered") from exc
    return _tokens(user)


@router.post("/auth/login")
def login(body: Credentials, db: Session = Depends(get_db)) -> dict:
    user = db.scalar(select(User).where(User.email == body.email.lower()))
    if user is None or not verify_password(body.password, user.password_hash):
        raise HTTPException(401, "invalid credentials")
    return _tokens(user)


@router.post("/auth/refresh")
def refresh(body: Refresh, db: Session = Depends(get_db)) -> dict:
    claims = decode_token(body.refresh_token, kind="refresh")
    user = db.get(User, claims.id)
    if user is None:
        raise HTTPException(401, "unknown user")
    return {"access_token": make_token(user.id, user.role, user.tenant_id)}


@router.get("/me")
def me(user: Principal = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    row = db.get(User, user.id)
    return {"id": row.id, "email": row.email, "full_name": row.full_name, "role": row.role, "tenant_id": row.tenant_id}


@router.get("/tenants")
def list_tenants(state: str | None = None, q: str | None = None, limit: int = 50,
                 _: Principal = Depends(current_user), db: Session = Depends(get_db)) -> list[dict]:
    """Hospital directory: public information any signed-in user may browse."""
    stmt = select(Tenant).order_by(Tenant.name).limit(min(limit, 200))
    if state:
        stmt = stmt.where(Tenant.state == state.upper())
    if q:
        stmt = stmt.where(Tenant.name.ilike(f"%{q}%"))
    return [{"id": t.id, "name": t.name, "city": t.city, "state": t.state} for t in db.scalars(stmt)]


@router.post("/tenants", status_code=201)
def create_tenant(body: TenantIn, _: Principal = Depends(require("tenant.create")),
                  db: Session = Depends(get_write_db)) -> dict:
    tenant = Tenant(name=body.name, ccn=body.ccn, city=body.city, state=body.state, settings={})
    db.add(tenant)
    db.commit()
    return {"id": tenant.id, "name": tenant.name}


@router.get("/tenants/{tenant_id}/config")
def read_config(tenant_id: int, user: Principal = Depends(require("tenant.read")),
                db: Session = Depends(get_db)) -> dict:
    enforce_tenant(user, tenant_id, "tenant.read")
    tenant = db.get(Tenant, tenant_id)
    if tenant is None:
        raise HTTPException(404, "not found")
    return {"id": tenant.id, "settings": tenant.settings}


@router.put("/tenants/{tenant_id}/config")
def update_config(tenant_id: int, body: TenantConfig, user: Principal = Depends(require("tenant.configure")),
                  db: Session = Depends(get_write_db)) -> dict:
    enforce_tenant(user, tenant_id, "tenant.configure")
    tenant = db.get(Tenant, tenant_id)
    if tenant is None:
        raise HTTPException(404, "not found")
    tenant.settings = body.settings
    db.add(AuditLog(tenant_id=tenant_id, actor_id=user.id, action="tenant.configure"))
    db.commit()
    return {"id": tenant.id, "settings": tenant.settings}


@router.post("/staff", status_code=201)
def create_staff(body: StaffIn, user: Principal = Depends(require("staff.manage")),
                 db: Session = Depends(get_write_db)) -> dict:
    enforce_tenant(user, body.tenant_id, "staff.manage")
    if body.role not in (Role.DOCTOR, Role.STAFF, Role.HOSPITAL_ADMIN):
        raise HTTPException(422, "role cannot be assigned here")
    hashed = hash_password(body.password)  # before any database access: hashing is slow
    if db.get(Tenant, body.tenant_id) is None:
        raise HTTPException(404, "tenant not found")
    row = User(email=body.email.lower(), password_hash=hashed, full_name=body.full_name,
               role=body.role.value, tenant_id=body.tenant_id)
    db.add(row)
    db.add(AuditLog(tenant_id=body.tenant_id, actor_id=user.id, action="staff.create", detail=row.email))
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "email already registered") from exc
    return {"id": row.id, "email": row.email, "role": row.role, "tenant_id": row.tenant_id}


@router.get("/tenants/{tenant_id}/staff")
def list_staff(tenant_id: int, user: Principal = Depends(require("staff.manage")),
               db: Session = Depends(get_db)) -> list[dict]:
    enforce_tenant(user, tenant_id, "staff.manage")
    rows = db.scalars(select(User).where(User.tenant_id == tenant_id).order_by(User.id).limit(200))
    return [{"id": u.id, "email": u.email, "full_name": u.full_name, "role": u.role} for u in rows]


@router.get("/tenants/{tenant_id}/doctors")
def list_doctors(tenant_id: int, _: Principal = Depends(current_user), db: Session = Depends(get_db)) -> list[dict]:
    """Doctor directory used to book appointments. Names only."""
    rows = db.scalars(select(User).where(User.tenant_id == tenant_id, User.role == Role.DOCTOR.value).limit(200))
    return [{"id": u.id, "full_name": u.full_name} for u in rows]


@router.post("/care-relationships", status_code=201)
def add_care(body: CareIn, user: Principal = Depends(require("care.manage")),
             db: Session = Depends(get_write_db)) -> dict:
    enforce_tenant(user, body.tenant_id, "care.manage")
    patient = db.get(User, body.patient_id)
    if patient is None or patient.role != Role.PATIENT.value:
        raise HTTPException(404, "patient not found")
    row = CareRelationship(patient_id=body.patient_id, tenant_id=body.tenant_id)
    db.add(row)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        row = db.scalar(select(CareRelationship).where(CareRelationship.patient_id == body.patient_id,
                                                       CareRelationship.tenant_id == body.tenant_id))
    return {"id": row.id, "patient_id": row.patient_id, "tenant_id": row.tenant_id}


@router.get("/tenants/{tenant_id}/patients")
def list_care_patients(tenant_id: int, user: Principal = Depends(require("care.manage")),
                       db: Session = Depends(get_db)) -> list[dict]:
    enforce_tenant(user, tenant_id, "care.manage")
    rows = db.execute(select(User).join(CareRelationship, CareRelationship.patient_id == User.id)
                      .where(CareRelationship.tenant_id == tenant_id).limit(200)).scalars()
    return [{"id": u.id, "full_name": u.full_name, "email": u.email} for u in rows]


@router.get("/tenants/{tenant_id}/audit-logs")
def read_audit(tenant_id: int, limit: int = 100, user: Principal = Depends(require("audit.read")),
               db: Session = Depends(get_db)) -> list[dict]:
    enforce_tenant(user, tenant_id, "audit.read")
    rows = db.scalars(select(AuditLog).where(AuditLog.tenant_id == tenant_id)
                      .order_by(AuditLog.id.desc()).limit(min(limit, 500)))
    return [{"id": a.id, "actor_id": a.actor_id, "action": a.action, "detail": a.detail, "ts": a.ts.isoformat()}
            for a in rows]


@router.delete("/audit-logs/{log_id}", status_code=204)
def delete_audit(log_id: int, _: Principal = Depends(require("audit.delete")), db: Session = Depends(get_write_db)) -> None:
    db.execute(delete(AuditLog).where(AuditLog.id == log_id))
    db.commit()

"""Authentication, RBAC and the tenant predicate.

Auth(u, x, a) = P(role(u), a) AND [ tenant(u) == tenant(x) OR S(u) ]
Role checks and tenant checks are separate functions on purpose: a correct role
never implies access to another hospital's resource.
"""
from __future__ import annotations

import queue
import threading
from dataclasses import dataclass
from datetime import timedelta
from enum import Enum

import bcrypt
import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from . import config
from .db import SessionLocal, get_db, utcnow


class Role(str, Enum):
    PATIENT = "PATIENT"
    DOCTOR = "DOCTOR"
    STAFF = "STAFF"
    HOSPITAL_ADMIN = "HOSPITAL_ADMIN"
    SYSTEM_ADMIN = "SYSTEM_ADMIN"


# Role-permission relation P(role, action).
PERMISSIONS: dict[str, set[Role]] = {
    "tenant.read": {Role.HOSPITAL_ADMIN, Role.SYSTEM_ADMIN},
    "tenant.configure": {Role.HOSPITAL_ADMIN, Role.SYSTEM_ADMIN},
    "tenant.create": {Role.SYSTEM_ADMIN},
    "staff.manage": {Role.HOSPITAL_ADMIN, Role.SYSTEM_ADMIN},
    "audit.read": {Role.HOSPITAL_ADMIN, Role.SYSTEM_ADMIN},
    "audit.delete": {Role.SYSTEM_ADMIN},
    "bed.manage": {Role.STAFF, Role.HOSPITAL_ADMIN, Role.SYSTEM_ADMIN},
    "booking.create": {Role.PATIENT, Role.STAFF, Role.HOSPITAL_ADMIN},
    "booking.view_tenant": {Role.STAFF, Role.HOSPITAL_ADMIN, Role.SYSTEM_ADMIN},
    "appointment.create": {Role.PATIENT, Role.STAFF},
    "appointment.view_tenant": {Role.DOCTOR, Role.STAFF, Role.HOSPITAL_ADMIN},
    "report.upload": {Role.PATIENT, Role.DOCTOR, Role.STAFF},
    "report.review": {Role.DOCTOR},
    "care.manage": {Role.DOCTOR, Role.STAFF, Role.HOSPITAL_ADMIN},
    "patient.view_clinical": {Role.DOCTOR},
    "prescription.create": {Role.DOCTOR},
    "inventory.read": {Role.DOCTOR, Role.STAFF, Role.HOSPITAL_ADMIN},
    "inventory.manage": {Role.STAFF, Role.HOSPITAL_ADMIN},
    "sourcing.read": {Role.DOCTOR, Role.STAFF, Role.HOSPITAL_ADMIN},
    "claim.review": {Role.STAFF, Role.HOSPITAL_ADMIN},
    "claim.submit": {Role.PATIENT, Role.STAFF},
    "policy.manage": {Role.PATIENT},
}


@dataclass(frozen=True)
class Principal:
    id: int
    role: Role
    tenant_id: int | None
    email: str = ""

    @property
    def is_system(self) -> bool:
        return self.role == Role.SYSTEM_ADMIN


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode(), bcrypt.gensalt(config.BCRYPT_ROUNDS)).decode()


def verify_password(password: str, hashed: str) -> bool:
    return bcrypt.checkpw(password.encode(), hashed.encode())


def make_token(user_id: int, role: str, tenant_id: int | None, kind: str = "access") -> str:
    ttl = timedelta(minutes=config.ACCESS_TTL_MINUTES) if kind == "access" else timedelta(days=config.REFRESH_TTL_DAYS)
    return jwt.encode({"sub": str(user_id), "role": role, "tenant": tenant_id, "typ": kind,
                       "exp": utcnow() + ttl}, config.JWT_SECRET, algorithm="HS256")


def decode_token(token: str, kind: str = "access") -> Principal:
    try:
        claims = jwt.decode(token, config.JWT_SECRET, algorithms=["HS256"])
    except jwt.PyJWTError as exc:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid or expired token") from exc
    if claims.get("typ") != kind:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "wrong token type")
    return Principal(int(claims["sub"]), Role(claims["role"]), claims.get("tenant"))


_bearer = HTTPBearer(auto_error=False)


def current_user(creds: HTTPAuthorizationCredentials | None = Depends(_bearer)) -> Principal:
    if creds is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "authentication required")
    return decode_token(creds.credentials)


_audit_queue: queue.Queue = queue.Queue()
_audit_lock = threading.Lock()
_audit_thread: threading.Thread | None = None


def _audit_writer() -> None:
    """Denials are written here, outside the request. The denied request may itself hold
    the database write lock, and its rollback must not erase the record."""
    from .modules.core.models import AuditLog
    while True:
        row = _audit_queue.get()
        db = SessionLocal()
        try:
            db.add(AuditLog(**row))
            db.commit()
        except Exception:
            db.rollback()
        finally:
            db.close()
            _audit_queue.task_done()


def _audit_denied(user: Principal, action: str, reason: str, tenant_id: int | None) -> None:
    global _audit_thread
    with _audit_lock:
        if _audit_thread is None:
            _audit_thread = threading.Thread(target=_audit_writer, daemon=True, name="audit-writer")
            _audit_thread.start()
    _audit_queue.put({"tenant_id": user.tenant_id, "actor_id": user.id, "action": f"DENIED:{action}",
                      "detail": f"{reason}; target_tenant={tenant_id}"})


def require(action: str):
    """FastAPI dependency: enforces P(role, action)."""
    def check(user: Principal = Depends(current_user)) -> Principal:
        if user.role not in PERMISSIONS[action]:
            _audit_denied(user, action, "role_violation", None)
            raise HTTPException(status.HTTP_403_FORBIDDEN, "role not permitted")
        return user
    return check


def enforce_tenant(user: Principal, tenant_id: int | None, action: str = "") -> None:
    """The tenant predicate for a hospital-scoped resource. Called after the role check."""
    if user.is_system or (tenant_id is not None and user.tenant_id == tenant_id):
        return
    _audit_denied(user, action, "tenant_mismatch", tenant_id)
    raise HTTPException(status.HTTP_403_FORBIDDEN, "resource belongs to another hospital")


__all__ = ["Depends", "Principal", "Role", "Session", "current_user", "decode_token", "enforce_tenant",
           "get_db", "hash_password", "make_token", "require", "verify_password"]

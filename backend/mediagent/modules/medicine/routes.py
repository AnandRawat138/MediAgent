"""Medicine sourcing and insurance orchestration."""
from __future__ import annotations

from datetime import date

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ...db import get_db, get_write_db, utcnow
from ...events import EventBus, emit
from ...security import Principal, Role, current_user, enforce_tenant, require
from .models import InsuranceClaim, InsurancePolicy, InventoryItem, SourcingOrder

router = APIRouter(tags=["medicine"])


class InventoryIn(BaseModel):
    ndc: str
    generic_name: str
    brand_name: str = ""
    dosage_form: str = ""
    strength: str = ""
    quantity: int = Field(ge=0)


class StockChange(BaseModel):
    quantity: int = Field(ge=0)


class PolicyIn(BaseModel):
    payer: str
    member_number: str
    valid_until: date


class ClaimIn(BaseModel):
    tenant_id: int
    policy_id: int
    amount: float = Field(gt=0)
    description: str = ""
    patient_id: int | None = None


class ClaimDecision(BaseModel):
    approve: bool


def _item_json(i: InventoryItem) -> dict:
    return {"id": i.id, "tenant_id": i.tenant_id, "ndc": i.ndc, "generic_name": i.generic_name,
            "brand_name": i.brand_name, "dosage_form": i.dosage_form, "strength": i.strength, "quantity": i.quantity}


def _claim_json(c: InsuranceClaim) -> dict:
    return {"id": c.id, "tenant_id": c.tenant_id, "policy_id": c.policy_id, "patient_id": c.patient_id,
            "amount": c.amount, "description": c.description, "status": c.status}


@router.get("/tenants/{tenant_id}/inventory")
def list_inventory(tenant_id: int, q: str | None = None, limit: int = 50,
                   user: Principal = Depends(require("inventory.read")), db: Session = Depends(get_db)) -> list[dict]:
    enforce_tenant(user, tenant_id, "inventory.read")
    stmt = select(InventoryItem).where(InventoryItem.tenant_id == tenant_id).order_by(InventoryItem.generic_name).limit(min(limit, 200))
    if q:
        stmt = stmt.where(InventoryItem.generic_name.ilike(f"{q}%"))
    return [_item_json(i) for i in db.scalars(stmt)]


@router.post("/tenants/{tenant_id}/inventory", status_code=201)
def add_inventory(tenant_id: int, body: InventoryIn, user: Principal = Depends(require("inventory.manage")),
                  db: Session = Depends(get_write_db)) -> dict:
    enforce_tenant(user, tenant_id, "inventory.manage")
    item = InventoryItem(tenant_id=tenant_id, **body.model_dump())
    db.add(item)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "this hospital already stocks that product") from exc
    return _item_json(item)


@router.put("/inventory/{item_id}")
def set_stock(item_id: int, body: StockChange, user: Principal = Depends(require("inventory.manage")),
              db: Session = Depends(get_write_db)) -> dict:
    item = db.get(InventoryItem, item_id)
    if item is None:
        raise HTTPException(404, "item not found")
    enforce_tenant(user, item.tenant_id, "inventory.manage")
    item.quantity = body.quantity
    db.commit()
    return _item_json(item)


@router.get("/tenants/{tenant_id}/sourcing-orders")
def list_sourcing(tenant_id: int, user: Principal = Depends(require("sourcing.read")),
                  db: Session = Depends(get_db)) -> list[dict]:
    enforce_tenant(user, tenant_id, "sourcing.read")
    rows = db.scalars(select(SourcingOrder).where(SourcingOrder.tenant_id == tenant_id).order_by(SourcingOrder.id.desc()).limit(200))
    return [{"id": s.id, "prescription_id": s.prescription_id, "inventory_item_id": s.inventory_item_id, "status": s.status} for s in rows]


@router.get("/insurance/policies")
def my_policies(user: Principal = Depends(require("policy.manage")), db: Session = Depends(get_db)) -> list[dict]:
    rows = db.scalars(select(InsurancePolicy).where(InsurancePolicy.patient_id == user.id))
    return [{"id": p.id, "payer": p.payer, "member_number": p.member_number, "valid_until": p.valid_until.isoformat()} for p in rows]


@router.post("/insurance/policies", status_code=201)
def add_policy(body: PolicyIn, user: Principal = Depends(require("policy.manage")),
               db: Session = Depends(get_write_db)) -> dict:
    row = InsurancePolicy(patient_id=user.id, **body.model_dump())
    db.add(row)
    db.commit()
    return {"id": row.id, "payer": row.payer, "member_number": row.member_number, "valid_until": row.valid_until.isoformat()}


@router.post("/insurance/claims", status_code=201)
def submit_claim(body: ClaimIn, user: Principal = Depends(require("claim.submit")),
                 db: Session = Depends(get_write_db)) -> dict:
    policy = db.get(InsurancePolicy, body.policy_id)
    if policy is None:
        raise HTTPException(404, "policy not found")
    if user.role == Role.PATIENT:
        if policy.patient_id != user.id:
            raise HTTPException(403, "not your policy")
    else:
        enforce_tenant(user, body.tenant_id, "claim.submit")
    if policy.valid_until < utcnow().date():
        raise HTTPException(422, "policy has expired")
    row = InsuranceClaim(tenant_id=body.tenant_id, policy_id=body.policy_id, patient_id=policy.patient_id,
                         amount=body.amount, description=body.description)
    db.add(row)
    db.flush()
    emit(db, "CLAIM_SUBMITTED", {"claim_id": row.id, "notify_user_ids": [policy.patient_id], "message": "Insurance claim submitted."},
         tenant_id=body.tenant_id)
    db.commit()
    return _claim_json(row)


@router.get("/insurance/claims/mine")
def my_claims(user: Principal = Depends(current_user), db: Session = Depends(get_db)) -> list[dict]:
    return [_claim_json(c) for c in db.scalars(select(InsuranceClaim).where(InsuranceClaim.patient_id == user.id).limit(100))]


@router.get("/tenants/{tenant_id}/insurance/claims")
def tenant_claims(tenant_id: int, user: Principal = Depends(require("claim.review")),
                  db: Session = Depends(get_db)) -> list[dict]:
    enforce_tenant(user, tenant_id, "claim.review")
    return [_claim_json(c) for c in db.scalars(select(InsuranceClaim).where(InsuranceClaim.tenant_id == tenant_id).limit(200))]


@router.post("/insurance/claims/{claim_id}/decision")
def decide_claim(claim_id: int, body: ClaimDecision, user: Principal = Depends(require("claim.review")),
                 db: Session = Depends(get_write_db)) -> dict:
    claim = db.get(InsuranceClaim, claim_id)
    if claim is None:
        raise HTTPException(404, "claim not found")
    enforce_tenant(user, claim.tenant_id, "claim.review")
    if claim.status != "SUBMITTED":
        raise HTTPException(409, "claim already decided")
    claim.status = "APPROVED" if body.approve else "REJECTED"
    emit(db, "CLAIM_DECIDED", {"claim_id": claim.id, "notify_user_ids": [claim.patient_id],
                               "message": f"Insurance claim {claim.status.lower()}."}, tenant_id=claim.tenant_id)
    db.commit()
    return _claim_json(claim)


def _source_prescription(db: Session, ev: dict) -> None:
    """Reserve stock for a new prescription. The stock decrement is a guarded update,
    so concurrent prescriptions cannot drive quantity below zero."""
    p = ev["payload"]
    item = db.scalar(select(InventoryItem).where(InventoryItem.tenant_id == ev["tenant_id"],
                                                 InventoryItem.generic_name.ilike(p["medication"]),
                                                 InventoryItem.quantity > 0).limit(1))
    reserved = False
    if item is not None:
        reserved = db.execute(update(InventoryItem).where(InventoryItem.id == item.id, InventoryItem.quantity > 0)
                              .values(quantity=InventoryItem.quantity - 1)).rowcount == 1
    status = "RESERVED" if reserved else "OUT_OF_STOCK"
    db.add(SourcingOrder(tenant_id=ev["tenant_id"], prescription_id=p["prescription_id"],
                         inventory_item_id=item.id if reserved else None, status=status))
    emit(db, "MEDICINE_SOURCED", {"prescription_id": p["prescription_id"], "status": status,
                                  "notify_user_ids": [p["patient_id"], p["doctor_id"]],
                                  "message": f"Medicine sourcing: {status.replace('_', ' ').lower()}."},
         tenant_id=ev["tenant_id"])


def register_consumers(bus: EventBus) -> None:
    bus.subscribe("PRESCRIPTION_CREATED", "medicine-sourcing", _source_prescription)

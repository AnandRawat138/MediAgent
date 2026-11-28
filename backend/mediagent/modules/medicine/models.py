from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import Date, DateTime, Float, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from ...db import Base, utcnow


class InventoryItem(Base):
    """Hospital-scoped stock line. Drug identity comes from the FDA NDC directory."""
    __tablename__ = "inventory_items"
    __table_args__ = (UniqueConstraint("tenant_id", "ndc"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), index=True)
    ndc: Mapped[str] = mapped_column(String(20), index=True)
    generic_name: Mapped[str] = mapped_column(String(300), index=True)
    brand_name: Mapped[str] = mapped_column(String(300), default="")
    dosage_form: Mapped[str] = mapped_column(String(100), default="")
    strength: Mapped[str] = mapped_column(String(200), default="")
    quantity: Mapped[int] = mapped_column(Integer, default=0)


class SourcingOrder(Base):
    __tablename__ = "sourcing_orders"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), index=True)
    prescription_id: Mapped[int] = mapped_column(Integer, index=True, unique=True)
    inventory_item_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    status: Mapped[str] = mapped_column(String(20))  # RESERVED, OUT_OF_STOCK
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class InsurancePolicy(Base):
    __tablename__ = "insurance_policies"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    patient_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    payer: Mapped[str] = mapped_column(String(200))
    member_number: Mapped[str] = mapped_column(String(60))
    valid_until: Mapped[date] = mapped_column(Date)


class InsuranceClaim(Base):
    """Hospital-scoped: a claim is reviewed by the hospital that delivered the care."""
    __tablename__ = "insurance_claims"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), index=True)
    policy_id: Mapped[int] = mapped_column(ForeignKey("insurance_policies.id"), index=True)
    patient_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    amount: Mapped[float] = mapped_column(Float)
    description: Mapped[str] = mapped_column(String(300), default="")
    status: Mapped[str] = mapped_column(String(16), default="SUBMITTED")  # SUBMITTED APPROVED REJECTED
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

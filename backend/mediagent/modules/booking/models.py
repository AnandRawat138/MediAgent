from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, Integer, String, text
from sqlalchemy.orm import Mapped, mapped_column

from ...db import Base, utcnow


class Ward(Base):
    __tablename__ = "wards"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), index=True)
    name: Mapped[str] = mapped_column(String(100))


class Bed(Base):
    """status is the conceptual Lock-Confirm state: AVAILABLE, TEMPORARILY_LOCKED, CONFIRMED."""
    __tablename__ = "beds"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), index=True)
    ward_id: Mapped[int] = mapped_column(ForeignKey("wards.id"), index=True)
    label: Mapped[str] = mapped_column(String(40))
    status: Mapped[str] = mapped_column(String(24), default="AVAILABLE", index=True)


class Booking(Base):
    __tablename__ = "bookings"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), index=True)
    bed_id: Mapped[int] = mapped_column(ForeignKey("beds.id"), index=True)
    patient_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    status: Mapped[str] = mapped_column(String(24), index=True)  # TEMPORARILY_LOCKED CONFIRMED CANCELLED EXPIRED RELEASED
    expires_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


# Database-level guard, enabled only in the lock modes that declare it.
ACTIVE_BOOKING_INDEX_DDL = text(
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_bed_active_booking ON bookings(bed_id) "
    "WHERE status IN ('TEMPORARILY_LOCKED','CONFIRMED')")


class Appointment(Base):
    __tablename__ = "appointments"
    __table_args__ = (
        Index("uq_doctor_slot_booked", "doctor_id", "slot_start", unique=True,
              sqlite_where=text("status = 'BOOKED'")),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), index=True)
    doctor_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    patient_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    slot_start: Mapped[datetime] = mapped_column(DateTime)
    status: Mapped[str] = mapped_column(String(16), default="BOOKED")

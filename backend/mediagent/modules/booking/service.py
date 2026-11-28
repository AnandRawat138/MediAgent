"""Two-Phase Lock--Confirm reservation protocol.

Phase 1: a short coordination step protects AVAILABLE -> TEMPORARILY_LOCKED and
commits a persistent hold with an expiry. The mutex is released at once; it is
never held across the user's decision interval.
Phase 2: confirmation is validated against durable state and committed in one
transaction, so a client whose hold expired cannot confirm.

LOCK_MODE selects the Phase 1 coordination, so the layers can be measured apart:
  none       read availability, then write in a separate transaction (no protection)
  local      threading.Lock around that read-then-write (protects one process only)
  redis      Redis mutex around that read-then-write
  tx         read and write in one BEGIN IMMEDIATE transaction (database serialisation)
  cas        conditional UPDATE ... WHERE status='AVAILABLE'
  unique     no coordination; a partial unique index rejects a second active booking
  redis_cas  Redis mutex, conditional UPDATE and the unique index (the default)
"""
from __future__ import annotations

import logging
import threading
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import timedelta

import redis
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from ... import config
from ...db import SessionLocal, WriteSession, utcnow
from ...events import emit
from ..core.models import User
from .models import Bed, Booking

log = logging.getLogger("mediagent.booking")

_redis = redis.Redis.from_url(config.REDIS_URL, socket_timeout=5, socket_connect_timeout=2, protocol=2)
_local_locks: dict[int, threading.Lock] = {}
_local_guard = threading.Lock()
_RELEASE = "if redis.call('get',KEYS[1])==ARGV[1] then return redis.call('del',KEYS[1]) else return 0 end"


class Conflict(Exception):
    """The resource is not available to this request."""


class LockTimeout(Exception):
    """The coordination mutex could not be acquired in the allowed wait."""


@dataclass
class HoldResult:
    booking: Booking
    lock_ms: float | None
    lock_backend: str


def _local_lock(bed_id: int) -> threading.Lock:
    with _local_guard:
        return _local_locks.setdefault(bed_id, threading.Lock())


@contextmanager
def _local_mutex(bed_id: int):
    lock = _local_lock(bed_id)
    start = time.perf_counter()
    if not lock.acquire(timeout=config.MUTEX_WAIT_S):
        raise LockTimeout()
    try:
        yield (time.perf_counter() - start) * 1000, "local"
    finally:
        lock.release()


@contextmanager
def _redis_mutex(bed_id: int):
    key, token = f"mediagent:bed:{bed_id}", uuid.uuid4().hex
    start = time.perf_counter()
    deadline = start + config.MUTEX_WAIT_S
    delay = 0.001
    try:
        while not _redis.set(key, token, nx=True, px=config.MUTEX_TTL_MS):
            if time.perf_counter() > deadline:
                raise LockTimeout()
            time.sleep(delay)
            delay = min(delay * 2, 0.05)
    except redis.RedisError as exc:
        # Degraded mode. The fallback protects a single process only, so it is logged.
        log.error("redis unavailable (%s); using process-local fallback", exc)
        with _local_mutex(bed_id) as (ms, _):
            yield ms, "local-fallback"
        return
    try:
        yield (time.perf_counter() - start) * 1000, "redis"
    finally:
        try:
            _redis.eval(_RELEASE, 1, key, token)
        except redis.RedisError as exc:  # the mutex TTL bounds this case
            log.error("redis release failed: %s", exc)


def _new_hold(bed: Bed, patient_id: int) -> Booking:
    return Booking(tenant_id=bed.tenant_id, bed_id=bed.id, patient_id=patient_id, status="TEMPORARILY_LOCKED",
                   expires_at=utcnow() + timedelta(seconds=config.HOLD_TTL_SECONDS))


def _hold_event(db, booking: Booking) -> None:
    emit(db, "BED_LOCKED", {"booking_id": booking.id, "bed_id": booking.bed_id, "notify_user_ids": [booking.patient_id],
                            "message": "Bed held. Confirm before the hold expires."}, tenant_id=booking.tenant_id)


def _read_then_write(bed_id: int, patient_id: int) -> Booking:
    """Check-then-book in two separate transactions: the classic race if unprotected."""
    reader = SessionLocal()
    try:
        bed = reader.get(Bed, bed_id)
        if bed is None or bed.status != "AVAILABLE":
            raise Conflict()
        tenant_id, ward_id, label = bed.tenant_id, bed.ward_id, bed.label
    finally:
        reader.close()
    db = WriteSession()
    try:
        booking = _new_hold(Bed(id=bed_id, tenant_id=tenant_id, ward_id=ward_id, label=label), patient_id)
        db.add(booking)
        db.execute(update(Bed).where(Bed.id == bed_id).values(status="TEMPORARILY_LOCKED"))
        db.flush()
        _hold_event(db, booking)
        db.commit()
        return booking
    finally:
        db.close()


def _in_one_transaction(bed_id: int, patient_id: int) -> Booking:
    db = WriteSession()
    try:
        bed = db.get(Bed, bed_id)
        if bed is None or bed.status != "AVAILABLE":
            raise Conflict()
        booking = _new_hold(bed, patient_id)
        db.add(booking)
        bed.status = "TEMPORARILY_LOCKED"
        db.flush()
        _hold_event(db, booking)
        db.commit()
        return booking
    finally:
        db.close()


def _compare_and_swap(bed_id: int, patient_id: int) -> Booking:
    db = WriteSession()
    try:
        won = db.execute(update(Bed).where(Bed.id == bed_id, Bed.status == "AVAILABLE")
                         .values(status="TEMPORARILY_LOCKED")).rowcount
        if not won:
            db.rollback()
            raise Conflict()
        booking = _new_hold(db.get(Bed, bed_id), patient_id)
        db.add(booking)
        db.flush()
        _hold_event(db, booking)
        db.commit()
        return booking
    except IntegrityError as exc:
        db.rollback()
        raise Conflict() from exc
    finally:
        db.close()


def _rely_on_index(bed_id: int, patient_id: int) -> Booking:
    try:
        return _read_then_write(bed_id, patient_id)
    except IntegrityError as exc:
        raise Conflict() from exc


def acquire_hold(bed_id: int, patient_id: int) -> HoldResult:
    mode = config.LOCK_MODE
    if mode == "none":
        return HoldResult(_read_then_write(bed_id, patient_id), None, "none")
    if mode == "tx":
        return HoldResult(_in_one_transaction(bed_id, patient_id), None, "tx")
    if mode == "cas":
        return HoldResult(_compare_and_swap(bed_id, patient_id), None, "cas")
    if mode == "unique":
        return HoldResult(_rely_on_index(bed_id, patient_id), None, "unique")
    if mode == "local":
        with _local_mutex(bed_id) as (ms, backend):
            return HoldResult(_read_then_write(bed_id, patient_id), ms, backend)
    if mode == "redis":
        with _redis_mutex(bed_id) as (ms, backend):
            return HoldResult(_read_then_write(bed_id, patient_id), ms, backend)
    if mode == "redis_cas":
        with _redis_mutex(bed_id) as (ms, backend):
            return HoldResult(_compare_and_swap(bed_id, patient_id), ms, backend)
    raise ValueError(f"unknown lock mode {mode}")


def confirm_hold(booking_id: int) -> Booking:
    db = WriteSession()
    try:
        now = utcnow()
        won = db.execute(update(Booking).where(Booking.id == booking_id, Booking.status == "TEMPORARILY_LOCKED",
                                               Booking.expires_at > now)
                         .values(status="CONFIRMED", confirmed_at=now)).rowcount
        if not won:
            db.rollback()
            raise Conflict()
        booking = db.get(Booking, booking_id)
        db.execute(update(Bed).where(Bed.id == booking.bed_id).values(status="CONFIRMED"))
        emit(db, "BED_BOOKED", {"booking_id": booking.id, "bed_id": booking.bed_id,
                                "notify_user_ids": [booking.patient_id], "message": "Bed reservation confirmed."},
             tenant_id=booking.tenant_id)
        db.commit()
        return booking
    finally:
        db.close()


def end_booking(booking_id: int, from_status: str, to_status: str, event: str, message: str) -> Booking:
    """Move a booking out of from_status and return its bed to availability."""
    db = WriteSession()
    try:
        won = db.execute(update(Booking).where(Booking.id == booking_id, Booking.status == from_status)
                         .values(status=to_status)).rowcount
        if not won:
            db.rollback()
            raise Conflict()
        booking = db.get(Booking, booking_id)
        db.execute(update(Bed).where(Bed.id == booking.bed_id).values(status="AVAILABLE"))
        emit(db, event, {"booking_id": booking.id, "bed_id": booking.bed_id, "notify_user_ids": [booking.patient_id],
                         "message": message}, tenant_id=booking.tenant_id)
        db.commit()
        return booking
    finally:
        db.close()


def sweep_expired() -> int:
    """Recover abandoned holds. Safe in every worker: the conditional update wins once."""
    reader = SessionLocal()
    try:
        expired = reader.scalars(select(Booking.id).where(Booking.status == "TEMPORARILY_LOCKED",
                                                          Booking.expires_at <= utcnow()).limit(500)).all()
    finally:
        reader.close()
    n = 0
    for booking_id in expired:
        try:
            end_booking(booking_id, "TEMPORARILY_LOCKED", "EXPIRED", "BED_HOLD_EXPIRED",
                        "Your bed hold expired and the bed was released.")
            n += 1
        except Conflict:
            continue
    return n


def patient_exists(db, patient_id: int) -> bool:
    user = db.get(User, patient_id)
    return user is not None and user.role == "PATIENT"

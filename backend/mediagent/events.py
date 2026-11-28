"""Domain events: state commit -> event publication -> consumer reaction -> notification.

emit() is called inside the business transaction. In outbox mode the event row
commits atomically with the state change, so a crash after commit cannot lose it.
In direct mode the event lives only in process memory after commit.
"""
from __future__ import annotations

import json
import logging
import os
import queue
import threading
import time
import uuid
from collections import defaultdict
from typing import Callable

from sqlalchemy import Float, Integer, String, Text, UniqueConstraint, event as sa_event, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Mapped, Session, mapped_column

from . import config
from .db import Base, SessionLocal

log = logging.getLogger("mediagent.events")
WORKER_ID = f"{os.getpid()}-{uuid.uuid4().hex[:6]}"
CLAIM_TIMEOUT_SECONDS = float(os.environ.get("MEDIAGENT_CLAIM_TIMEOUT_SECONDS", "30"))


class OutboxEvent(Base):
    __tablename__ = "outbox_events"
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    type: Mapped[str] = mapped_column(String(64), index=True)
    tenant_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    payload: Mapped[str] = mapped_column(Text)
    created_ts: Mapped[float] = mapped_column(Float)
    published_ts: Mapped[float | None] = mapped_column(Float, nullable=True, index=True)
    delivered_ts: Mapped[float | None] = mapped_column(Float, nullable=True, index=True)
    claimed_by: Mapped[str | None] = mapped_column(String(48), nullable=True)


class ConsumerReceipt(Base):
    """One row per (event, consumer): gives at-least-once delivery idempotent effect."""
    __tablename__ = "consumer_receipts"
    __table_args__ = (UniqueConstraint("event_id", "consumer"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    event_id: Mapped[str] = mapped_column(String(32), index=True)
    event_type: Mapped[str] = mapped_column(String(64))
    consumer: Mapped[str] = mapped_column(String(48))
    published_ts: Mapped[float] = mapped_column(Float)
    received_ts: Mapped[float] = mapped_column(Float)
    done_ts: Mapped[float] = mapped_column(Float)
    worker: Mapped[str] = mapped_column(String(48))


class ConsumerFailure(Base):
    __tablename__ = "consumer_failures"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    event_id: Mapped[str] = mapped_column(String(32))
    consumer: Mapped[str] = mapped_column(String(48))
    error: Mapped[str] = mapped_column(Text)
    ts: Mapped[float] = mapped_column(Float)


Handler = Callable[[Session, dict], None]


class EventBus:
    """In-process publish/subscribe with isolated consumers."""

    def __init__(self):
        self.handlers: dict[str, list[tuple[str, Handler]]] = defaultdict(list)
        self.queue: queue.Queue = queue.Queue()
        self.wake = threading.Event()
        self.stop_flag = threading.Event()
        self.threads: list[threading.Thread] = []

    def subscribe(self, event_type: str, consumer: str, handler: Handler) -> None:
        self.handlers[event_type].append((consumer, handler))

    def start(self) -> None:
        self.threads = [threading.Thread(target=self._run_queue, daemon=True, name="event-consumer")]
        if config.EVENT_DURABILITY == "outbox":
            self.threads.append(threading.Thread(target=self._run_outbox, daemon=True, name="outbox"))
        for t in self.threads:
            t.start()

    def stop(self) -> None:
        self.stop_flag.set()
        self.wake.set()
        self.queue.put(None)
        for t in self.threads:
            t.join(timeout=5)

    def publish(self, ev: dict) -> None:
        ev["published_ts"] = time.time()
        self.queue.put(ev)

    def _run_queue(self) -> None:
        while True:
            ev = self.queue.get()
            if ev is None:
                return
            self.deliver(ev)

    def deliver(self, ev: dict) -> None:
        """Each consumer runs in its own transaction, so one failing cannot affect another.
        An outbox row counts as delivered only after its consumers have run; a worker crash
        before that leaves it to be reclaimed, and the receipts make redelivery harmless."""
        received = time.time()
        for consumer, handler in self.handlers.get(ev["type"], []):
            db = SessionLocal()
            try:
                if config.FAULT_CONSUMER == consumer:
                    raise RuntimeError("injected consumer fault")
                # Idempotency: the receipt commits with the consumer's effects.
                db.add(ConsumerReceipt(event_id=ev["id"], event_type=ev["type"], consumer=consumer,
                                       published_ts=ev["published_ts"], received_ts=received,
                                       done_ts=received, worker=WORKER_ID))
                db.flush()
                handler(db, ev)
                db.commit()
            except IntegrityError:
                db.rollback()  # already processed by an earlier delivery attempt
            except Exception as exc:
                db.rollback()
                log.warning("consumer %s failed on %s: %s", consumer, ev["id"], exc)
                self._record_failure(ev["id"], consumer, exc)
            finally:
                db.close()
        if config.EVENT_DURABILITY == "outbox":
            db = SessionLocal()
            try:
                db.execute(update(OutboxEvent).where(OutboxEvent.id == ev["id"]).values(delivered_ts=time.time()))
                db.commit()
            finally:
                db.close()

    @staticmethod
    def _record_failure(event_id: str, consumer: str, exc: Exception) -> None:
        db = SessionLocal()
        try:
            db.add(ConsumerFailure(event_id=event_id, consumer=consumer, error=str(exc), ts=time.time()))
            db.commit()
        finally:
            db.close()

    def _run_outbox(self) -> None:
        while not self.stop_flag.is_set():
            self.wake.wait(timeout=config.OUTBOX_POLL_SECONDS)
            self.wake.clear()
            try:
                self.drain_outbox()
            except Exception as exc:  # the database may be briefly busy; the next poll retries
                log.warning("outbox drain failed: %s", exc)

    def drain_outbox(self) -> int:
        db = SessionLocal()
        sent = 0
        try:
            stale = time.time() - CLAIM_TIMEOUT_SECONDS
            claimable = (OutboxEvent.delivered_ts.is_(None),
                         or_(OutboxEvent.published_ts.is_(None), OutboxEvent.published_ts < stale))
            rows = db.execute(select(OutboxEvent.id).where(*claimable)
                              .order_by(OutboxEvent.created_ts).limit(200)).scalars().all()
            db.rollback()
            for event_id in rows:
                # Atomic claim: one worker publishes a given row unless its claim goes stale.
                won = db.execute(update(OutboxEvent).where(OutboxEvent.id == event_id, *claimable)
                                 .values(published_ts=time.time(), claimed_by=WORKER_ID)).rowcount
                db.commit()
                if not won:
                    continue
                row = db.get(OutboxEvent, event_id)
                ev = {"id": row.id, "type": row.type, "tenant_id": row.tenant_id,
                      "payload": json.loads(row.payload)}
                db.rollback()
                self.publish(ev)
                sent += 1
        finally:
            db.close()
        return sent


bus = EventBus()


def emit(db: Session, event_type: str, payload: dict, tenant_id: int | None = None) -> str:
    """Register an event inside the current transaction. It takes effect only on commit."""
    event_id = uuid.uuid4().hex
    if config.EVENT_DURABILITY == "outbox":
        db.add(OutboxEvent(id=event_id, type=event_type, tenant_id=tenant_id,
                           payload=json.dumps(payload), created_ts=time.time()))
        db.info["wake_outbox"] = True
    else:
        db.info.setdefault("pending_events", []).append(
            {"id": event_id, "type": event_type, "tenant_id": tenant_id, "payload": payload})
    return event_id


@sa_event.listens_for(Session, "after_commit")
def _after_commit(session: Session) -> None:
    for ev in session.info.pop("pending_events", []):
        bus.publish(ev)
    if session.info.pop("wake_outbox", False):
        bus.wake.set()


@sa_event.listens_for(Session, "after_rollback")
def _after_rollback(session: Session) -> None:
    session.info.pop("pending_events", None)
    session.info.pop("wake_outbox", None)

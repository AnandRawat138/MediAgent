"""Real-time notification channel. The worker holding a user's socket may differ from the
worker that processed the event, so delivery fans out through Redis when configured."""
from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
from collections import defaultdict

import redis
from fastapi import APIRouter, Depends, HTTPException, WebSocket, WebSocketDisconnect
from sqlalchemy import select
from sqlalchemy.orm import Session

from ... import config
from ...db import get_db, get_write_db
from ...events import EventBus
from ...security import Principal, current_user, decode_token
from .models import Notification

router = APIRouter(tags=["notifications"])
log = logging.getLogger("mediagent.notifications")
CHANNEL = "mediagent:notifications"
NOTIFY_EVENTS = ["BED_LOCKED", "BED_BOOKED", "BED_HOLD_EXPIRED", "BED_HOLD_CANCELLED", "BED_RELEASED",
                 "APPOINTMENT_BOOKED", "REPORT_ANALYZED", "REPORT_FAILED", "REPORT_REVIEWED",
                 "PRESCRIPTION_CREATED", "MEDICINE_SOURCED", "CLAIM_SUBMITTED", "CLAIM_DECIDED"]


class SocketHub:
    def __init__(self):
        self.sockets: dict[int, set[WebSocket]] = defaultdict(set)
        self.loop: asyncio.AbstractEventLoop | None = None
        self.redis = redis.Redis.from_url(config.REDIS_URL, protocol=2) if config.EVENT_FANOUT == "redis" else None

    def send_local(self, message: dict) -> None:
        """Called from worker threads; hands the send to the event loop."""
        if self.loop is None:
            return
        for user_id in message["user_ids"]:
            for socket in list(self.sockets.get(user_id, ())):
                asyncio.run_coroutine_threadsafe(self._send(socket, user_id, message), self.loop)

    async def _send(self, socket: WebSocket, user_id: int, message: dict) -> None:
        try:
            await socket.send_text(json.dumps(message))
        except Exception:
            self.sockets[user_id].discard(socket)

    def fan_out(self, message: dict) -> None:
        if self.redis is None:
            self.send_local(message)
            return
        try:
            self.redis.publish(CHANNEL, json.dumps(message))
        except redis.RedisError as exc:
            log.error("fan-out failed, delivering locally: %s", exc)
            self.send_local(message)

    def listen(self) -> None:
        pubsub = self.redis.pubsub(ignore_subscribe_messages=True)
        pubsub.subscribe(CHANNEL)
        for item in pubsub.listen():
            self.send_local(json.loads(item["data"]))


hub = SocketHub()


def _notify(db: Session, ev: dict) -> None:
    user_ids = list(dict.fromkeys(ev["payload"].get("notify_user_ids", [])))
    for user_id in user_ids:
        db.add(Notification(user_id=user_id, event_id=ev["id"], event_type=ev["type"],
                            message=ev["payload"].get("message", "")))
    db.flush()
    # The socket message is sent after this consumer's commit in spirit: a lost socket
    # message is recoverable because the notification row is the durable record.
    hub.fan_out({"event_id": ev["id"], "type": ev["type"], "message": ev["payload"].get("message", ""),
                 "user_ids": user_ids, "published_ts": ev["published_ts"], "sent_ts": time.time()})


def register_consumers(bus: EventBus) -> None:
    for event_type in NOTIFY_EVENTS:
        bus.subscribe(event_type, "notifications", _notify)


def on_startup(loop):
    hub.loop = loop
    if hub.redis is not None:
        threading.Thread(target=hub.listen, daemon=True, name="notification-fanout").start()


@router.get("/notifications")
def list_notifications(limit: int = 50, user: Principal = Depends(current_user), db: Session = Depends(get_db)) -> list[dict]:
    rows = db.scalars(select(Notification).where(Notification.user_id == user.id)
                      .order_by(Notification.id.desc()).limit(min(limit, 200)))
    return [{"id": n.id, "type": n.event_type, "message": n.message, "read": n.read, "ts": n.ts.isoformat() + "Z"} for n in rows]


@router.post("/notifications/{notification_id}/read")
def mark_read(notification_id: int, user: Principal = Depends(current_user), db: Session = Depends(get_write_db)) -> dict:
    row = db.get(Notification, notification_id)
    if row is None or row.user_id != user.id:
        raise HTTPException(404, "not found")
    row.read = True
    db.commit()
    return {"id": row.id, "read": True}


@router.websocket("/ws")
async def socket_endpoint(socket: WebSocket, token: str) -> None:
    await socket.accept()  # accept first, so the client can see why it is being closed
    try:
        user = decode_token(token)
    except HTTPException:
        await socket.close(code=4401, reason="token expired or invalid")
        return
    hub.sockets[user.id].add(socket)
    try:
        while True:
            await socket.receive_text()
    except WebSocketDisconnect:
        pass
    finally:
        hub.sockets[user.id].discard(socket)

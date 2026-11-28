"""Runtime configuration. Every experimental condition is selected by environment variable."""
from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _env(name: str, default: str) -> str:
    return os.environ.get(f"MEDIAGENT_{name}", default)


DB_URL = _env("DB_URL", f"sqlite:///{(ROOT / 'data' / 'mediagent.db').as_posix()}")
UPLOAD_DIR = Path(_env("UPLOAD_DIR", str(ROOT / "data" / "uploads")))

# Lock-Confirm Phase 1 coordination: none | local | redis | cas | redis_cas | unique
LOCK_MODE = _env("LOCK_MODE", "redis_cas")
REDIS_URL = _env("REDIS_URL", "redis://127.0.0.1:6379/0")
MUTEX_TTL_MS = int(_env("MUTEX_TTL_MS", "5000"))
MUTEX_WAIT_S = float(_env("MUTEX_WAIT_S", "10"))
HOLD_TTL_SECONDS = int(_env("HOLD_TTL_SECONDS", str(15 * 60)))
CLEANUP_INTERVAL_SECONDS = float(_env("CLEANUP_INTERVAL_SECONDS", "30"))

# outbox: event row committed with the state change. direct: published after commit, memory only.
EVENT_DURABILITY = _env("EVENT_DURABILITY", "outbox")
# memory: notifications reach sockets of this worker only. redis: fan out to all workers.
EVENT_FANOUT = _env("EVENT_FANOUT", "redis")
OUTBOX_POLL_SECONDS = float(_env("OUTBOX_POLL_SECONDS", "0.2"))
RECORD_EVENT_RECEIPTS = _env("RECORD_EVENT_RECEIPTS", "0") == "1"
FAULT_CONSUMER = _env("FAULT_CONSUMER", "")  # name of a consumer to fail, for fault-injection tests

JWT_SECRET = _env("JWT_SECRET", "dev-only-secret-change-before-any-deployment-000")
ACCESS_TTL_MINUTES = int(_env("ACCESS_TTL_MINUTES", "30"))
REFRESH_TTL_DAYS = int(_env("REFRESH_TTL_DAYS", "7"))
BCRYPT_ROUNDS = int(_env("BCRYPT_ROUNDS", "12"))

LLM_MODEL = _env("LLM_MODEL", "qwen2.5:14b")
LLM_ENABLED = _env("LLM_ENABLED", "1") == "1"
PROCESSED_DIR = Path(_env("PROCESSED_DIR", str(ROOT / "data" / "processed")))

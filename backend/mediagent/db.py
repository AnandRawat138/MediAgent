from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import create_engine, event
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from . import config


class Base(DeclarativeBase):
    pass


engine = create_engine(
    config.DB_URL,
    connect_args={"check_same_thread": False, "timeout": 60} if config.DB_URL.startswith("sqlite") else {},
    # Never block on the pool. A sync route's response is serialised on the same thread pool that
    # routes run on, while its session still holds a connection. A bounded pool can therefore
    # deadlock under a burst: threads wait for connections held by requests that wait for threads.
    # SQLite connections are cheap, so overflow is unlimited. A server database would instead need
    # the session released before the response is serialised.
    pool_size=64, max_overflow=-1,
)

if config.DB_URL.startswith("sqlite"):
    @event.listens_for(engine, "connect")
    def _sqlite_pragmas(conn, _record):
        cur = conn.cursor()
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA synchronous=NORMAL")
        cur.execute("PRAGMA foreign_keys=ON")
        cur.execute("PRAGMA busy_timeout=60000")
        cur.close()
        # Python's sqlite3 otherwise opens transactions lazily in ways that hide
        # the isolation behaviour; SQLAlchemy's documented recipe makes BEGIN explicit.
        conn.isolation_level = None

    @event.listens_for(engine, "begin")
    def _sqlite_begin(conn):
        # BEGIN IMMEDIATE takes SQLite's single write lock up front, so a read-then-write
        # transaction cannot fail on a stale snapshot. Read sessions stay deferred.
        conn.exec_driver_sql("BEGIN IMMEDIATE" if conn.get_execution_options().get("immediate") else "BEGIN")

SessionLocal = sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)
WriteSession = sessionmaker(bind=engine.execution_options(immediate=True), expire_on_commit=False, autoflush=False)


# Async generators so that cleanup runs on the event loop and never queues for a worker thread.
async def get_db():
    db: Session = SessionLocal()
    try:
        yield db
    finally:
        db.close()


async def get_write_db():
    db: Session = WriteSession()
    try:
        yield db
    finally:
        db.close()


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)

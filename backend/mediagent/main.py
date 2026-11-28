"""Application entry point with dynamic module registration."""
from __future__ import annotations

import asyncio
import faulthandler
import importlib
import logging
import os
import pkgutil
import sys
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from sqlalchemy.exc import OperationalError

from . import config, modules
from .db import Base, engine
from .events import bus

log = logging.getLogger("mediagent")
MODULE_REGISTRY: dict[str, dict] = {}


def discover_modules() -> list:
    """Each sub-package of mediagent.modules exposing routes.router is a module.
    Modules are mounted without the core importing their internals."""
    found = []
    for info in pkgutil.iter_modules(modules.__path__):
        routes = importlib.import_module(f"{modules.__name__}.{info.name}.routes")
        found.append((info.name, routes))
    return found


_discovered = discover_modules()


def init_db() -> None:
    with engine.begin() as conn:
        Base.metadata.create_all(conn)


@asynccontextmanager
async def lifespan(app: FastAPI):
    dump_after = os.environ.get("MEDIAGENT_DUMP_STACKS_AFTER")
    if dump_after:  # diagnostics only
        faulthandler.dump_traceback_later(float(dump_after), repeat=False, file=sys.stderr)
    init_db()
    bus.start()
    tasks = []
    for name, routes in _discovered:
        hook = getattr(routes, "on_startup", None)
        if hook:
            result = hook(asyncio.get_running_loop())
            if asyncio.iscoroutine(result):
                tasks.append(asyncio.create_task(result, name=f"{name}-startup"))
    yield
    for t in tasks:
        t.cancel()
    bus.stop()


app = FastAPI(title="MediAgent", version="1.0.0", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
                   allow_methods=["*"], allow_headers=["*"])



@app.exception_handler(OperationalError)
async def database_busy(_: Request, exc: OperationalError) -> JSONResponse:
    # A busy database is a retryable server condition, reported as such.
    log.warning("database error: %s", exc.orig)
    return JSONResponse({"detail": "database busy"}, status_code=503, headers={"Retry-After": "1"})


for _name, _routes in _discovered:
    app.include_router(_routes.router, prefix=getattr(_routes, "PREFIX", "/api"))
    register = getattr(_routes, "register_consumers", None)
    if register:
        register(bus)
    MODULE_REGISTRY[_name] = {"routes": len(_routes.router.routes),
                              "consumers": bool(register)}


@app.get("/health")
def health() -> dict:
    return {"status": "ok", "lock_mode": config.LOCK_MODE, "event_durability": config.EVENT_DURABILITY,
            "event_fanout": config.EVENT_FANOUT, "modules": MODULE_REGISTRY}


_dist = Path(__file__).resolve().parents[2] / "frontend" / "dist"
if _dist.exists():
    app.mount("/", StaticFiles(directory=_dist, html=True), name="frontend")

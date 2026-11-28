"""Start and stop the real system: Redis and uvicorn workers on a fresh copy of the seeded database."""
from __future__ import annotations

import json
import os
import random
import shutil
import socket
import sqlite3
import subprocess
import sys
import time
import urllib.request
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RUNS = ROOT / "data" / "runs"
TEMPLATE_DB = RUNS / "template.db"
TEMPLATE_MANIFEST = RUNS / "template.json"
PY = str(ROOT / ".venv" / "Scripts" / "python.exe")
REDIS = str(ROOT / "tools" / "redis" / "redis-server.exe")
REDIS_CLI = str(ROOT / "tools" / "redis" / "redis-cli.exe")
PORT = 8765
BASE = f"http://127.0.0.1:{PORT}"


def kill_tree(proc) -> None:
    for one in proc if isinstance(proc, list) else [proc]:
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(one.pid)], capture_output=True)
        try:
            one.wait(timeout=10)
        except subprocess.TimeoutExpired:
            pass


def ensure_template() -> dict:
    RUNS.mkdir(parents=True, exist_ok=True)
    if not TEMPLATE_DB.exists():
        env = {**os.environ, "MEDIAGENT_DB_URL": f"sqlite:///{TEMPLATE_DB.as_posix()}",
               "MEDIAGENT_ACCESS_TTL_MINUTES": str(60 * 24 * 60)}  # test tokens outlast the experiments
        subprocess.run([PY, str(ROOT / "experiments/seed.py"), "--out", str(TEMPLATE_MANIFEST)], env=env, check=True)
        con = sqlite3.connect(TEMPLATE_DB)
        con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        con.close()
    return json.loads(TEMPLATE_MANIFEST.read_text())


def fresh_db(name: str) -> Path:
    ensure_template()
    path = RUNS / f"{name}.db"
    for suffix in ("", "-wal", "-shm"):
        Path(str(path) + suffix).unlink(missing_ok=True)
    shutil.copy(TEMPLATE_DB, path)
    return path


def start_redis() -> subprocess.Popen:
    proc = subprocess.Popen([REDIS, "--port", "6379", "--save", "", "--appendonly", "no"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(50):
        if subprocess.run([REDIS_CLI, "ping"], capture_output=True, text=True).stdout.strip() == "PONG":
            return proc
        time.sleep(0.1)
    raise RuntimeError("redis did not start")


def flush_redis() -> None:
    subprocess.run([REDIS_CLI, "flushall"], capture_output=True)


def port_free(port: int) -> bool:
    with socket.socket() as probe:
        return probe.connect_ex(("127.0.0.1", port)) != 0


active_bases = [BASE]


def u(path: str) -> str:
    """An absolute URL on one of the running server processes, as a load balancer would choose."""
    return random.choice(active_bases) + path


def start_server(db: Path, workers: int, log_name: str = "server", **env_overrides) -> list[subprocess.Popen]:
    """Independent single-process servers on consecutive ports, not uvicorn --workers: on Windows a
    socket shared between processes sporadically strands accepted connections. Clients spread across
    the ports, which also matches how instances sit behind a load balancer in a real deployment."""
    env = {**os.environ, "MEDIAGENT_DB_URL": f"sqlite:///{db.as_posix()}", "PYTHONPATH": str(ROOT / "backend"),
           "MEDIAGENT_LLM_ENABLED": "0", "MEDIAGENT_CLEANUP_INTERVAL_SECONDS": "3600"}
    env.update({f"MEDIAGENT_{k}": str(v) for k, v in env_overrides.items()})
    ports = [PORT + i for i in range(workers)]
    for port in ports:
        for _ in range(100):  # the previous run's sockets may take a moment to go
            if port_free(port):
                break
            time.sleep(0.2)
        else:
            raise RuntimeError(f"port {port} is still in use; a previous server must be stopped first")
    logfile = (RUNS / f"{log_name}.log").open("w")
    procs = [subprocess.Popen([PY, "-m", "uvicorn", "mediagent.main:app", "--host", "127.0.0.1", "--port", str(port),
                               "--log-level", "warning", "--no-access-log", "--backlog", "4096"],
                              env=env, stdout=logfile, stderr=subprocess.STDOUT) for port in ports]
    deadline = time.time() + 120
    for port in ports:
        while True:
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=2) as r:
                    health = json.load(r)
                if "modules" not in health or health.get("lock_mode") != env.get("MEDIAGENT_LOCK_MODE", health.get("lock_mode")):
                    kill_tree(procs)
                    raise RuntimeError(f"unexpected service on port {port}: {health}")
                break
            except RuntimeError:
                raise
            except Exception:
                if time.time() > deadline:
                    kill_tree(procs)
                    raise RuntimeError(f"server did not start; see {logfile.name}")
                time.sleep(0.2)
    active_bases[:] = [f"http://127.0.0.1:{port}" for port in ports]
    return procs


@contextmanager
def system(name: str, workers: int = 4, redis_on: bool = True, keep_db: bool = False, **env):
    db = fresh_db(name)
    rd = None
    if redis_on:
        rd = start_redis()
        flush_redis()
    server = start_server(db, workers, log_name=name, **env)
    try:
        yield db
    finally:
        kill_tree(server)
        if rd:
            kill_tree(rd)
        time.sleep(0.5)
        if not keep_db:
            for suffix in ("", "-wal", "-shm"):
                try:
                    Path(str(db) + suffix).unlink(missing_ok=True)
                except PermissionError:
                    pass


def host_info() -> dict:
    import platform
    info = {"os": platform.platform(), "python": sys.version.split()[0]}
    try:
        out = subprocess.run(["powershell", "-c", "$c=Get-CimInstance Win32_Processor; $c.Name; $c.NumberOfCores; $c.NumberOfLogicalProcessors; [math]::Round((Get-CimInstance Win32_ComputerSystem).TotalPhysicalMemory/1GB,1)"],
                             capture_output=True, text=True, timeout=30).stdout.split("\n")
        info.update(cpu=out[0].strip(), cores=out[1].strip(), threads=out[2].strip(), ram_gb=out[3].strip())
    except Exception as exc:
        info["error"] = str(exc)
    return info

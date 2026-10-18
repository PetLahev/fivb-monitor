"""Minimal single-process administration of the FIVB statistics ETL."""
from __future__ import annotations

import os
import secrets
import subprocess
import sys
import threading
from collections import deque
from datetime import datetime
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from pydantic import BaseModel, Field

router = APIRouter(prefix="/stats", tags=["stats-admin"])
security = HTTPBasic()
BASE_DIR = Path(__file__).resolve().parent
STATS_DIR = Path(os.getenv("STATS_DIR", str(BASE_DIR / "stats"))).resolve()
EXPORT_DIR = Path(os.getenv("STATS_EXPORT_DIR", str(STATS_DIR / "exports"))).resolve()
PAGE = BASE_DIR / "templates" / "stats_admin.html"

_lock = threading.Lock()
_state = {
    "running": False,
    "year": None,
    "mode": None,
    "step": None,
    "result": None,
    "error": None,
    "started_at": None,
    "finished_at": None,
    "logs": deque(maxlen=1200),
}


def require_auth(credentials: HTTPBasicCredentials = Depends(security)) -> None:
    username = os.getenv("STATS_ADMIN_USER")
    password = os.getenv("STATS_ADMIN_PASSWORD")
    if not username or not password:
        raise HTTPException(status_code=503, detail="Stats administrator credentials not configured")
    if not (secrets.compare_digest(credentials.username.encode(), username.encode()) and
            secrets.compare_digest(credentials.password.encode(), password.encode())):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid login",
            headers={"WWW-Authenticate": "Basic realm=FIVB Stats"},
        )


class RunRequest(BaseModel):
    year: int = Field(ge=2000, le=2100)
    mode: Literal["all", "export"] = "all"


def _append(message: str) -> None:
    with _lock:
        _state["logs"].append(message.rstrip("\n"))


def _work(year: int, mode: str) -> None:
    filename = f"cze_beach_{year}.xlsx"
    output = EXPORT_DIR / filename
    stages = []
    if mode == "all":
        stages = [
            ("Turnaje", ["etl_tournaments.py", "--years", str(year)]),
            ("Rankingy", ["etl_rankings.py", "--years", str(year)]),
            ("Zápasy", ["etl_matches.py", "--years", str(year), "--country", "CZE"]),
        ]
    stages.append(("Excel", ["export_excel.py", "--years", str(year), "--out", str(output)]))

    try:
        if not STATS_DIR.is_dir():
            raise RuntimeError(f"Stats directory not found: {STATS_DIR}")
        EXPORT_DIR.mkdir(parents=True, exist_ok=True)
        for label, argv in stages:
            script = STATS_DIR / argv[0]
            if not script.is_file():
                raise RuntimeError(f"Script not found: {script}")
            with _lock:
                _state["step"] = label
            _append(f"\n=== {label}: {script.name} ===")
            # Inherit service environment, including DATABASE_URL_STATS.
            env = os.environ.copy()
            env["PYTHONUNBUFFERED"] = "1"
            with subprocess.Popen(
                [sys.executable, "-u", str(script), *argv[1:]],
                cwd=str(STATS_DIR),
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
            ) as process:
                assert process.stdout is not None
                for line in process.stdout:
                    _append(line)
                returncode = process.wait()
            if returncode != 0:
                raise RuntimeError(f"{label}: script exited with code {returncode}")
        if not output.is_file():
            raise RuntimeError(f"Export finished but file not found: {output}")
        _append("\nHOTOVO: Excel je pripraven ke stazeni.")
        with _lock:
            _state["result"] = filename
    except Exception as exc:
        _append(f"\nCHYBA: {exc}")
        with _lock:
            _state["error"] = str(exc)
    finally:
        with _lock:
            _state["running"] = False
            _state["finished_at"] = datetime.now().isoformat(timespec="seconds")


@router.get("", response_class=HTMLResponse, dependencies=[Depends(require_auth)])
def stats_page():
    return PAGE.read_text(encoding="utf-8")


@router.post("/run", dependencies=[Depends(require_auth)])
def start_stats(payload: RunRequest):
    with _lock:
        if _state["running"]:
            raise HTTPException(status_code=409, detail="An import/export is already running")
        _state.update(
            running=True, year=payload.year, mode=payload.mode, step="Starting",
            result=None, error=None, started_at=datetime.now().isoformat(timespec="seconds"),
            finished_at=None, logs=deque(maxlen=1200),
        )
    thread = threading.Thread(target=_work, args=(payload.year, payload.mode), daemon=True)
    thread.start()
    return {"message": "Started", "year": payload.year, "mode": payload.mode}


@router.get("/status", dependencies=[Depends(require_auth)])
def get_status():
    with _lock:
        return {**{k: v for k, v in _state.items() if k != "logs"}, "logs": list(_state["logs"])}


@router.get("/download", dependencies=[Depends(require_auth)])
def download():
    with _lock:
        filename = _state["result"]
        busy = _state["running"]
    if busy or not filename:
        raise HTTPException(status_code=404, detail="No completed export available")
    path = EXPORT_DIR / filename
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Export file missing")
    return FileResponse(path, filename=filename, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")

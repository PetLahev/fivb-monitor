"""Minimal single-process administration of the FIVB statistics ETL.

Also hosts the manual tournament corrections (tournament_class_override: classification
and/or type_label) used by v_tournament_class and therefore by the Excel export.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import subprocess
import sys
import threading
from collections import deque
from datetime import datetime
from pathlib import Path
import unicodedata
from typing import Any, Literal, Optional
from urllib.parse import urlsplit

import psycopg2
import psycopg2.extras
from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

router = APIRouter(prefix="/stats", tags=["stats-admin"])
security = HTTPBasic()
BASE_DIR = Path(__file__).resolve().parent
STATS_DIR = Path(os.getenv("STATS_DIR", str(BASE_DIR / "stats"))).resolve()
EXPORT_DIR = Path(os.getenv("STATS_EXPORT_DIR", str(STATS_DIR / "exports"))).resolve()
PAGE = BASE_DIR / "templates" / "stats_admin.html"
TOURNAMENTS_PAGE = BASE_DIR / "templates" / "stats_tournaments.html"

Classification = Literal["Core", "Zonal", "Ignore"]
MAX_BATCH = 200
MAX_LABEL_LENGTH = 100
MAX_LIST_ROWS = 2000

# Per-process secret: tokens stop working after a service restart (reload the page).
_CSRF_SECRET = secrets.token_bytes(32)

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


def require_auth(credentials: HTTPBasicCredentials = Depends(security)) -> str:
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
    return credentials.username


def csrf_token_for(username: str) -> str:
    return hmac.new(_CSRF_SECRET, username.encode(), hashlib.sha256).hexdigest()


def require_csrf(request: Request, username: str = Depends(require_auth)) -> str:
    """Protect state-changing requests: HTTP Basic credentials are sent by the browser automatically."""
    origin = request.headers.get("origin")
    if origin is not None:
        host = request.headers.get("host", "")
        if origin == "null" or urlsplit(origin).netloc.lower() != host.lower():
            raise HTTPException(status_code=403, detail="Požadavek z jiného webu byl odmítnut.")
    token = request.headers.get("x-csrf-token", "")
    if not secrets.compare_digest(token.encode(), csrf_token_for(username).encode()):
        raise HTTPException(status_code=403, detail="Neplatný bezpečnostní token. Obnovte stránku.")
    return username


def _stats_db():
    return psycopg2.connect(os.environ["DATABASE_URL_STATS"], cursor_factory=psycopg2.extras.DictCursor)


def _render(page: Path, username: str) -> HTMLResponse:
    html = page.read_text(encoding="utf-8").replace("__CSRF_TOKEN__", csrf_token_for(username))
    return HTMLResponse(html, headers={"Cache-Control": "no-store"})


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


@router.get("", response_class=HTMLResponse)
def stats_page(username: str = Depends(require_auth)):
    return _render(PAGE, username)


@router.post("/run", dependencies=[Depends(require_csrf)])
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


# ---------------------------------------------------------------------------
# Tournament corrections: classification and type_label, independently
#
# Only tournament_class_override is written. Effective values are always read
# from v_tournament_class (the same view the Excel export uses); source
# tournament rows, VIS types and the automatic rules are untouched.
# In an override row a NULL field means "use the automatic value".
# ---------------------------------------------------------------------------

FieldAction = Literal["keep", "set", "restore"]


def normalize_label(value: str) -> str:
    """Plain-text label: no control/format characters, single spaces, 1..MAX_LABEL_LENGTH chars."""
    if any(unicodedata.category(ch)[0] == "C" for ch in value):
        raise ValueError("Označení nesmí obsahovat řídicí znaky ani zalomení řádku.")
    value = " ".join(value.split())
    if not value:
        raise ValueError("Označení nesmí být prázdné; pro automatické označení zvolte obnovení.")
    if len(value) > MAX_LABEL_LENGTH:
        raise ValueError(f"Označení může mít nejvýše {MAX_LABEL_LENGTH} znaků.")
    return value


class _FieldChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: FieldAction = "keep"

    @model_validator(mode="after")
    def _value_only_with_set(self):
        if self.action == "set" and self.value is None:
            raise ValueError("Pro akci 'set' je nutné zadat hodnotu.")
        if self.action != "set" and self.value is not None:
            raise ValueError("Hodnotu lze zadat jen s akcí 'set'.")
        return self


class ClassificationChange(_FieldChange):
    value: Optional[Classification] = None


class LabelChange(_FieldChange):
    value: Optional[str] = None

    @field_validator("value")
    @classmethod
    def _label(cls, value: Optional[str]) -> Optional[str]:
        return None if value is None else normalize_label(value)


class _IdsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ids: list[int] = Field(min_length=1, max_length=MAX_BATCH)

    @field_validator("ids")
    @classmethod
    def _positive_unique(cls, ids: list[int]) -> list[int]:
        bad = [i for i in ids if i <= 0]
        if bad:
            raise ValueError(f"Neplatná ID turnajů: {bad}")
        return list(dict.fromkeys(ids))


class OverrideRequest(_IdsRequest):
    international: ClassificationChange = Field(default_factory=ClassificationChange)
    type_label: LabelChange = Field(default_factory=LabelChange)
    note: Optional[str] = Field(default=None, max_length=1000)

    @field_validator("international", mode="before")
    @classmethod
    def _shorthand(cls, value: Any) -> Any:
        # Backwards compatible form from #1: "international": "Core" means set Core.
        return {"action": "set", "value": value} if isinstance(value, str) else value

    @field_validator("note")
    @classmethod
    def _blank_note_is_none(cls, note: Optional[str]) -> Optional[str]:
        note = (note or "").strip()
        return note or None

    @model_validator(mode="after")
    def _something_to_do(self):
        if self.international.action == "keep" and self.type_label.action == "keep":
            raise ValueError("Zvolte změnu klasifikace nebo označení (obojí je 'ponechat').")
        return self


class ResetRequest(_IdsRequest):
    pass


def _missing(message: str, missing_ids: list[int]) -> HTTPException:
    return HTTPException(
        status_code=422,
        detail={"message": message, "missing_ids": missing_ids},
    )


def _like_pattern(q: str) -> str:
    return "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


_LIST_SQL = r"""
SELECT
  v.no_tournament, v.season, v.code, v.name, v.title, v.gender, v.type, v.status, v.start_date,
  v.international, v.international_auto, v.international_overridden,
  v.type_label, v.type_label_auto, v.type_label_overridden,
  (o.no_tournament IS NOT NULL) AS is_override,
  o.international AS override_international, o.type_label AS override_type_label,
  o.note, o.updated_at,
  (SELECT count(*) FROM tournament_ranking r WHERE r.no_tournament = v.no_tournament) AS ranking_count,
  (SELECT count(*) FROM beach_match m WHERE m.no_tournament = v.no_tournament) AS match_count
FROM v_tournament_class v
LEFT JOIN tournament_class_override o ON o.no_tournament = v.no_tournament
WHERE (%(season)s::int IS NULL OR v.season = %(season)s::int)
  AND (%(intl)s::text IS NULL OR v.international = %(intl)s::text)
  AND (NOT %(overridden)s OR o.no_tournament IS NOT NULL)
  AND (%(q)s::text IS NULL
       OR v.no_tournament::text = %(q)s::text
       OR v.name ILIKE %(like)s ESCAPE '\'
       OR v.title ILIKE %(like)s ESCAPE '\'
       OR v.type_label ILIKE %(like)s ESCAPE '\')
ORDER BY v.season DESC NULLS LAST, v.start_date NULLS LAST, v.no_tournament
LIMIT %(limit)s
"""

_STATE_SQL = """
SELECT v.no_tournament, COALESCE(v.title, v.name) AS name, v.type,
       v.international, v.international_auto, v.international_overridden,
       v.type_label, v.type_label_auto, v.type_label_overridden,
       (o.no_tournament IS NOT NULL) AS has_row,
       o.international AS o_international, o.type_label AS o_type_label, o.note
FROM v_tournament_class v
LEFT JOIN tournament_class_override o ON o.no_tournament = v.no_tournament
WHERE v.no_tournament = ANY(%s)
"""

_STATE_FIELDS = ("international", "international_overridden", "type_label", "type_label_overridden", "note")


def _override_state(cur, ids: list[int]) -> dict[int, dict]:
    cur.execute(_STATE_SQL, (ids,))
    return {int(r["no_tournament"]): dict(r) for r in cur.fetchall()}


def _lock_existing(cur, ids: list[int]) -> None:
    """Lock the tournaments (serialises concurrent edits) and reject the batch if any ID is unknown."""
    cur.execute("SELECT no_tournament FROM tournament WHERE no_tournament = ANY(%s) FOR UPDATE", (ids,))
    found = {int(r["no_tournament"]) for r in cur.fetchall()}
    missing = [i for i in ids if i not in found]
    if missing:
        raise _missing("Turnaje nebyly nalezeny, nic nebylo uloženo.", missing)


def _new_field(action: str, value: Optional[str], current: Optional[str]) -> Optional[str]:
    return {"keep": current, "set": value, "restore": None}[action]


def _apply(cur, ids: list[int], intl: ClassificationChange, label: LabelChange, note: Optional[str]) -> list[dict]:
    before = _override_state(cur, ids)
    upserts, deletes = [], []
    for i in ids:
        b = before[i]
        new_intl = _new_field(intl.action, intl.value, b["o_international"])
        new_label = _new_field(label.action, label.value, b["o_type_label"])
        if new_intl is None and new_label is None:
            if b["has_row"]:
                deletes.append(i)  # nothing left to correct: the row and its note go
            continue
        new_note = note if note is not None else b["note"]
        if b["has_row"] and (new_intl, new_label, new_note) == (b["o_international"], b["o_type_label"], b["note"]):
            continue  # unchanged: keep updated_at
        upserts.append((i, new_intl, new_label, new_note))

    if deletes:
        cur.execute("DELETE FROM tournament_class_override WHERE no_tournament = ANY(%s)", (deletes,))
    if upserts:
        psycopg2.extras.execute_values(
            cur,
            """
            INSERT INTO tournament_class_override (no_tournament, international, type_label, note, updated_at)
            VALUES %s
            ON CONFLICT (no_tournament) DO UPDATE SET
              international = EXCLUDED.international,
              type_label = EXCLUDED.type_label,
              note = EXCLUDED.note,
              updated_at = now()
            """,
            upserts,
            template="(%s, %s, %s, %s, now())",
        )
    after = _override_state(cur, ids)
    changed = {u[0] for u in upserts} | set(deletes)
    return [
        {
            "no_tournament": i,
            "name": after[i]["name"],
            "type": after[i]["type"],
            "changed": i in changed,
            "old": {k: before[i][k] for k in _STATE_FIELDS},
            "new": {k: after[i][k] for k in _STATE_FIELDS},
        }
        for i in ids
    ]


@router.get("/tournaments", response_class=HTMLResponse)
def tournaments_page(username: str = Depends(require_auth)):
    return _render(TOURNAMENTS_PAGE, username)


@router.get("/api/seasons", dependencies=[Depends(require_auth)])
def list_seasons():
    conn = _stats_db()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT DISTINCT season FROM tournament WHERE season IS NOT NULL ORDER BY season DESC")
            return {"seasons": [r["season"] for r in cur.fetchall()]}
    finally:
        conn.close()


@router.get("/api/tournaments", dependencies=[Depends(require_auth)])
def list_tournaments(
    season: Optional[int] = Query(None, ge=1900, le=2100),
    international: Optional[Classification] = None,
    overridden: bool = False,
    q: Optional[str] = Query(None, max_length=200),
):
    q = (q or "").strip() or None
    params = {
        "season": season,
        "intl": international,
        "overridden": overridden,
        "q": q,
        "like": _like_pattern(q) if q else None,
        "limit": MAX_LIST_ROWS + 1,
    }
    conn = _stats_db()
    try:
        with conn.cursor() as cur:
            cur.execute(_LIST_SQL, params)
            rows = [dict(r) for r in cur.fetchall()]
    finally:
        conn.close()
    return {
        "items": rows[:MAX_LIST_ROWS],
        "truncated": len(rows) > MAX_LIST_ROWS,
        "limit": MAX_LIST_ROWS,
    }


@router.post("/api/overrides", dependencies=[Depends(require_csrf)])
def set_overrides(payload: OverrideRequest):
    """Per field: keep, set or restore automatic. One transaction: all IDs or nothing."""
    conn = _stats_db()
    try:
        with conn:
            with conn.cursor() as cur:
                _lock_existing(cur, payload.ids)
                items = _apply(cur, payload.ids, payload.international, payload.type_label, payload.note)
    finally:
        conn.close()
    return {"count": sum(1 for i in items if i["changed"]), "items": items}


@router.post("/api/overrides/reset", dependencies=[Depends(require_csrf)])
def reset_overrides(payload: ResetRequest):
    """Restore both fields to automatic for IDs that have a manual correction."""
    ids = payload.ids
    conn = _stats_db()
    try:
        with conn:
            with conn.cursor() as cur:
                _lock_existing(cur, ids)
                cur.execute("SELECT no_tournament FROM tournament_class_override WHERE no_tournament = ANY(%s)", (ids,))
                have = {int(r["no_tournament"]) for r in cur.fetchall()}
                missing = [i for i in ids if i not in have]
                if missing:
                    raise _missing("Tyto turnaje nemají ruční přepis, nic nebylo změněno.", missing)
                items = _apply(cur, ids, ClassificationChange(action="restore"), LabelChange(action="restore"), None)
    finally:
        conn.close()
    return {"count": len(items), "items": items}

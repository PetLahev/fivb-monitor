"""Regression tests for the /stats ETL job endpoints (issue #7).

PR #4 added a function `_state(cur, ids)` to stats_admin.py that silently replaced
the module-level ETL job state dictionary `_state`, so /stats/status, /stats/run and
/stats/download failed with AttributeError / TypeError.

These tests need no PostgreSQL, no VIS API and no real ETL run:
- they don't use the database fixtures from conftest.py (`db`, `client`, `csrf`),
  which skip without DATABASE_URL_STATS_TEST;
- the background worker `_work` is replaced by a controllable fake;
- `subprocess.Popen` and `_stats_db` are replaced so any accidental real ETL or
  database access fails loudly;
- tournament override tests use an in-memory fake database cursor.
"""
from __future__ import annotations

import re
import threading
import time

import psycopg2.extras
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import stats_admin

USER = "admin"
PASSWORD = "test-password"
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
IDLE_KEYS = {"running", "year", "mode", "step", "result", "error", "started_at", "finished_at", "logs"}


def _forbidden(*args, **kwargs):
    raise AssertionError("must not be called in these tests (no real ETL, no database)")


class FakeWorker:
    """Replaces stats_admin._work: the job stays running until release() is called."""

    def __init__(self):
        self.calls: list[tuple[int, str]] = []
        self.started = threading.Event()
        self.finish = threading.Event()
        self.done = threading.Event()
        self.write_file = True

    def __call__(self, year: int, mode: str) -> None:
        self.calls.append((year, mode))
        self.started.set()
        filename = f"cze_beach_{year}.xlsx"
        try:
            if not self.finish.wait(timeout=10):
                raise RuntimeError("fake worker was never released")
            if self.write_file:
                (stats_admin.EXPORT_DIR / filename).write_bytes(b"fake xlsx")
            with stats_admin._lock:
                stats_admin._state["result"] = filename
        finally:
            with stats_admin._lock:
                stats_admin._state["running"] = False
                stats_admin._state["finished_at"] = "2026-01-01T00:00:00"
            self.done.set()

    def release(self) -> None:
        self.finish.set()
        assert self.done.wait(timeout=10), "fake worker did not finish"


def _reset_job_state() -> None:
    state = stats_admin._state
    if isinstance(state, dict):        # before the fix the name no longer refers to the dict
        with stats_admin._lock:
            state.update(running=False, year=None, mode=None, step=None, result=None, error=None,
                         started_at=None, finished_at=None)
            state["logs"].clear()


@pytest.fixture()
def worker(monkeypatch, tmp_path):
    fake = FakeWorker()
    monkeypatch.setattr(stats_admin, "_work", fake)
    monkeypatch.setattr(stats_admin.subprocess, "Popen", _forbidden)
    monkeypatch.setattr(stats_admin, "_stats_db", _forbidden)
    monkeypatch.setattr(stats_admin, "EXPORT_DIR", tmp_path)
    _reset_job_state()
    yield fake
    fake.finish.set()                  # never leave a thread waiting
    if fake.started.is_set():
        fake.done.wait(timeout=10)
    _reset_job_state()


@pytest.fixture()
def admin(worker, monkeypatch):
    monkeypatch.setenv("STATS_ADMIN_USER", USER)
    monkeypatch.setenv("STATS_ADMIN_PASSWORD", PASSWORD)
    app = FastAPI()
    app.include_router(stats_admin.router)
    with TestClient(app) as c:
        c.auth = (USER, PASSWORD)
        yield c


@pytest.fixture()
def csrf_headers(admin):
    html = admin.get("/stats").text
    token = re.search(r'name="csrf-token" content="([0-9a-f]+)"', html).group(1)
    return {"X-CSRF-Token": token}


def start(admin, headers, year=2026, mode="all"):
    return admin.post("/stats/run", json={"year": year, "mode": mode}, headers=headers)


def wait_running(admin, worker):
    assert worker.started.wait(timeout=10), "worker thread did not start"
    assert admin.get("/stats/status").json()["running"] is True


# --- module state -----------------------------------------------------------------

def test_job_state_is_a_dictionary_and_not_shadowed():
    assert isinstance(stats_admin._state, dict)
    assert IDLE_KEYS <= set(stats_admin._state)
    assert callable(stats_admin._override_state)


# --- 1. /stats/status ---------------------------------------------------------------

def test_status_when_idle(admin):
    resp = admin.get("/stats/status")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("application/json")
    body = resp.json()
    assert set(body) == IDLE_KEYS
    assert body["running"] is False
    assert body["logs"] == [] and body["result"] is None and body["error"] is None


def test_status_requires_login(admin):
    assert admin.get("/stats/status", auth=None).status_code == 401


# --- 2. /stats/run ----------------------------------------------------------------

def test_run_starts_job_with_auth_and_csrf(admin, worker, csrf_headers):
    resp = start(admin, csrf_headers, year=2025, mode="export")
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"message": "Started", "year": 2025, "mode": "export"}
    wait_running(admin, worker)
    assert worker.calls == [(2025, "export")]
    state = admin.get("/stats/status").json()
    assert (state["year"], state["mode"], state["step"]) == (2025, "export", "Starting")
    assert state["started_at"] is not None and state["finished_at"] is None

    worker.release()
    state = admin.get("/stats/status").json()
    assert state["running"] is False and state["result"] == "cze_beach_2025.xlsx"


@pytest.mark.parametrize("headers,auth,code", [
    ({}, (USER, PASSWORD), 403),                                      # no CSRF token
    ({"X-CSRF-Token": "0" * 64}, (USER, PASSWORD), 403),               # wrong token
    ({"X-CSRF-Token": "__from_page__", "Origin": "https://evil.example"}, (USER, PASSWORD), 403),
    ({"X-CSRF-Token": "__from_page__"}, None, 401),                   # no login
])
def test_run_rejected_without_auth_or_csrf(admin, worker, csrf_headers, headers, auth, code):
    headers = {k: (csrf_headers["X-CSRF-Token"] if v == "__from_page__" else v) for k, v in headers.items()}
    resp = admin.post("/stats/run", json={"year": 2026, "mode": "all"}, headers=headers, auth=auth)
    assert resp.status_code == code
    assert worker.calls == []
    assert admin.get("/stats/status").json()["running"] is False


# --- 3. second job while running ----------------------------------------------------

def test_second_job_while_running_returns_409(admin, worker, csrf_headers):
    assert start(admin, csrf_headers, year=2026).status_code == 200
    wait_running(admin, worker)

    resp = start(admin, csrf_headers, year=2024, mode="export")
    assert resp.status_code == 409
    assert resp.json()["detail"] == "An import/export is already running"
    assert worker.calls == [(2026, "all")]                            # no second worker
    state = admin.get("/stats/status").json()
    assert (state["running"], state["year"], state["mode"]) == (True, 2026, "all")

    worker.release()
    assert start(admin, csrf_headers, year=2024, mode="export").status_code == 200   # free again
    worker.done.wait(timeout=10)


# --- 4. /stats/download -------------------------------------------------------------

def test_download_without_export_returns_404(admin):
    resp = admin.get("/stats/download")
    assert resp.status_code == 404
    assert resp.json()["detail"] == "No completed export available"


def test_download_while_running_returns_404(admin, worker, csrf_headers):
    start(admin, csrf_headers)
    wait_running(admin, worker)
    assert admin.get("/stats/download").status_code == 404


def test_download_after_export(admin, worker, csrf_headers):
    start(admin, csrf_headers, year=2026)
    wait_running(admin, worker)
    worker.release()
    resp = admin.get("/stats/download")
    assert resp.status_code == 200
    assert resp.content == b"fake xlsx"
    assert resp.headers["content-type"] == XLSX
    assert 'filename="cze_beach_2026.xlsx"' in resp.headers["content-disposition"]


def test_download_when_export_file_is_missing(admin, worker, csrf_headers):
    worker.write_file = False
    start(admin, csrf_headers, year=2026)
    wait_running(admin, worker)
    worker.release()
    resp = admin.get("/stats/download")
    assert resp.status_code == 404
    assert resp.json()["detail"] == "Export file missing"


def test_download_requires_login(admin):
    assert admin.get("/stats/download", auth=None).status_code == 401


# --- 5. tournament overrides vs. ETL job state ---------------------------------------

class FakeOverrideDb:
    """In-memory stand-in for the few statements the override endpoints run."""

    def __init__(self, tournaments: dict[int, tuple[str, int]]):
        self.tournaments = tournaments              # id -> (name, type)
        self.overrides: dict[int, dict] = {}
        self._rows: list[dict] = []

    # connection protocol
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def cursor(self):
        return self

    def close(self):
        pass

    # cursor protocol
    def fetchall(self):
        return self._rows

    def execute(self, sql, params):
        ids = params[0]
        if "FROM tournament WHERE" in sql and "FOR UPDATE" in sql:
            self._rows = [{"no_tournament": i} for i in ids if i in self.tournaments]
        elif sql is stats_admin._STATE_SQL:
            self._rows = [self._state_row(i) for i in ids if i in self.tournaments]
        elif sql.startswith("SELECT no_tournament FROM tournament_class_override"):
            self._rows = [{"no_tournament": i} for i in ids if i in self.overrides]
        elif sql.startswith("DELETE FROM tournament_class_override"):
            for i in ids:
                self.overrides.pop(i, None)
            self._rows = []
        else:
            raise AssertionError(f"unexpected SQL: {sql}")

    def upsert(self, cur, sql, rows, template=None):
        assert cur is self and "INSERT INTO tournament_class_override" in sql
        for no, intl, label, note in rows:
            self.overrides[no] = {"international": intl, "type_label": label, "note": note}

    def _state_row(self, i):
        name, typ = self.tournaments[i]
        o = self.overrides.get(i)
        return {
            "no_tournament": i, "name": name, "type": typ,
            "international": (o and o["international"]) or "Ignore", "international_auto": "Ignore",
            "international_overridden": bool(o and o["international"]),
            "type_label": (o and o["type_label"]) or str(typ), "type_label_auto": str(typ),
            "type_label_overridden": bool(o and o["type_label"]),
            "has_row": o is not None,
            "o_international": o and o["international"], "o_type_label": o and o["type_label"],
            "note": o and o["note"],
        }


def test_override_operations_do_not_touch_etl_job_state(admin, worker, csrf_headers, monkeypatch):
    fake_db = FakeOverrideDb({8699: ("FISU World University Championship", 44)})
    monkeypatch.setattr(stats_admin, "_stats_db", lambda: fake_db)
    monkeypatch.setattr(psycopg2.extras, "execute_values", fake_db.upsert)

    job_state = stats_admin._state
    assert start(admin, csrf_headers, year=2026).status_code == 200
    wait_running(admin, worker)
    before = admin.get("/stats/status").json()

    resp = admin.post("/stats/api/overrides", headers=csrf_headers, json={
        "ids": [8699], "international": {"action": "set", "value": "Core"},
        "type_label": {"action": "set", "value": "World University Championships"},
    })
    assert resp.status_code == 200, resp.text
    item = resp.json()["items"][0]
    assert item["changed"] and item["old"]["international"] == "Ignore"
    assert item["new"]["international"] == "Core" and item["new"]["type_label"] == "World University Championships"
    assert admin.get("/stats/status").json() == before

    resp = admin.post("/stats/api/overrides/reset", headers=csrf_headers, json={"ids": [8699]})
    assert resp.status_code == 200, resp.text
    assert resp.json()["items"][0]["new"]["international"] == "Ignore"
    assert fake_db.overrides == {}
    assert admin.get("/stats/status").json() == before

    # Still the same dictionary, and the running job is still protected.
    assert stats_admin._state is job_state and isinstance(job_state, dict)
    assert start(admin, csrf_headers, year=2024).status_code == 409

    worker.release()
    state = admin.get("/stats/status").json()
    assert state["running"] is False and state["result"] == "cze_beach_2026.xlsx"
    assert admin.get("/stats/download").status_code == 200

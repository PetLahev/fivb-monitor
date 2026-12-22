"""Fixtures for the /stats classification override tests.

Requires a disposable PostgreSQL database whose name contains "test", e.g.

    DATABASE_URL_STATS_TEST=postgresql://postgres@localhost:5432/fivb_stats_test

The database is (re)initialised from schema_stats.sql and truncated before every
test. Without DATABASE_URL_STATS_TEST all tests in this folder are skipped.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path
from urllib.parse import urlsplit

import pytest

STATS_DIR = Path(__file__).resolve().parents[1]
REPO_DIR = STATS_DIR.parent
TEST_DB_URL = os.getenv("DATABASE_URL_STATS_TEST")

if TEST_DB_URL:
    if "test" not in urlsplit(TEST_DB_URL).path.lower():
        raise RuntimeError("DATABASE_URL_STATS_TEST must point to a database whose name contains 'test'")
    # Set before importing stats modules: their load_dotenv() never overrides existing variables,
    # so the real stats database from .env can't be used by accident.
    os.environ["DATABASE_URL_STATS"] = TEST_DB_URL

sys.path.insert(0, str(STATS_DIR))

ADMIN_USER = "admin"
ADMIN_PASSWORD = "test-password"

# The administrator's acceptance examples (issue #1). Attributes are chosen so the
# automatic rules give a different result than the expected manual classification;
# 6930/6931 and 8983/8984 mirror the production rows (type 54 / type 53 with status 0).
ACCEPTANCE = {
    8983: (2026, "BPT Futures Songkhla - CANCELLED", 53, 0, 0, "Core", "Ignore"),
    8984: (2026, "BPT Futures Songkhla - CANCELLED", 53, 0, 1, "Core", "Ignore"),
    7642: (2024, "Olympic Games Paris 2024", 1, 8, 0, "Ignore", "Core"),
    7643: (2024, "Olympic Games Paris 2024", 1, 8, 1, "Ignore", "Core"),
    7709: (2024, "FIVB BVB U19 WCHS Shangluo", 28, 8, 0, "Ignore", "Core"),
    7710: (2024, "FIVB BVB U19 WCHS Shangluo", 28, 8, 1, "Ignore", "Core"),
    7575: (2023, "BPT The Finals Doha", 54, 8, 0, "Ignore", "Core"),
    7576: (2023, "BPT The Finals Doha", 54, 8, 1, "Ignore", "Core"),
    6930: (2023, "BPT Finals Doha 2023", 54, 8, 1, "Ignore", "Core"),
    6931: (2023, "BPT Finals Doha 2023", 54, 8, 0, "Ignore", "Core"),
}
# id: (season, title, type, status, gender, automatic)
OTHERS = {
    9001: (2025, "Elite16 Existing 2025 Correction", 51, 8, 0, "Core"),   # has a pre-existing override
    9002: (2024, "Elite16 Unselected Neighbour", 51, 8, 0, "Core"),       # never touched by the tests
}
PRE_EXISTING_OVERRIDE = (9001, "Zonal", "2025 correction")
# Tournaments with a CZE team in the ranking and one match each (for export checks).
WITH_CZE_DATA = [7642, 7575, 8983, 9002]


def _require_db():
    if not TEST_DB_URL:
        pytest.skip("DATABASE_URL_STATS_TEST not set")


@pytest.fixture(scope="session")
def schema():
    _require_db()
    import psycopg2

    conn = psycopg2.connect(TEST_DB_URL)
    try:
        with conn, conn.cursor() as cur:
            cur.execute("DROP VIEW IF EXISTS v_tournament_class")
            cur.execute((REPO_DIR / "schema_stats.sql").read_text(encoding="utf-8"))
    finally:
        conn.close()


def tournament_rows():
    rows = []
    for no, (season, title, typ, st, g, *_rest) in {**ACCEPTANCE, **OTHERS}.items():
        rows.append({
            "no_tournament": no, "no_event": no * 10, "code": f"T{no}", "status": st,
            "name": title, "title": title, "start_date": f"{season}-06-01",
            "start_date_qual": None, "start_date_main_draw": f"{season}-06-01",
            "gender": g, "type": typ, "season": season,
            "organizer_type": 1, "organizer_code": "FIVB",
        })
    return rows


@pytest.fixture()
def db(schema):
    """Fresh fixture data for each test; yields an autocommit connection for assertions."""
    import psycopg2
    import psycopg2.extras
    import etl_tournaments

    conn = psycopg2.connect(TEST_DB_URL, cursor_factory=psycopg2.extras.DictCursor)
    with conn, conn.cursor() as cur:
        cur.execute("TRUNCATE tournament, tournament_ranking, beach_match, tournament_class_override")
    with conn:
        etl_tournaments.upsert_tournaments(conn, tournament_rows())
    with conn, conn.cursor() as cur:
        for i, no in enumerate(WITH_CZE_DATA):
            cur.execute(
                "INSERT INTO tournament_ranking (no_tournament, no_team, position, rank, team_fed_code, team_name, "
                "earned_points_team, earnings_total_team) VALUES (%s, 501, 5, 5, 'CZE', 'Schweiner/Perusic', 400, 5000), "
                "(%s, 502, 1, 1, 'BRA', 'Andre/George', 800, 30000)",
                (no, no),
            )
            cur.execute(
                "INSERT INTO beach_match (no_match, no_tournament, no_in_tournament, local_date, "
                "team_a_name, no_team_a, no_player_a1, no_player_a2, team_b_name, no_team_b, no_player_b1, no_player_b2, "
                "match_points_a, match_points_b, pts_a_set1, pts_b_set1, pts_a_set2, pts_b_set2) "
                "VALUES (%s, %s, 1, '2024-06-01', 'Schweiner/Perusic', 501, 101, 102, 'Andre/George', 502, 201, 202, "
                "2, 1, 21, 19, 21, 17)",
                (100000 + i, no),
            )
        no, intl, note = PRE_EXISTING_OVERRIDE
        cur.execute(
            "INSERT INTO tournament_class_override (no_tournament, international, note, updated_at) "
            "VALUES (%s, %s, %s, '2025-11-01T10:00:00+00')",
            (no, intl, note),
        )
    conn.autocommit = True
    yield conn
    conn.close()


@pytest.fixture()
def client(db, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    import stats_admin

    monkeypatch.setenv("STATS_ADMIN_USER", ADMIN_USER)
    monkeypatch.setenv("STATS_ADMIN_PASSWORD", ADMIN_PASSWORD)
    app = FastAPI()
    app.include_router(stats_admin.router)
    with TestClient(app) as c:
        c.auth = (ADMIN_USER, ADMIN_PASSWORD)
        yield c


@pytest.fixture()
def csrf(client):
    import re

    html = client.get("/stats/tournaments").text
    token = re.search(r'name="csrf-token" content="([0-9a-f]+)"', html).group(1)
    return {"X-CSRF-Token": token}

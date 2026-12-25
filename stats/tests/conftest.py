"""Fixtures for the /stats tournament correction tests.

Requires a disposable PostgreSQL database whose name contains "test", e.g.

    DATABASE_URL_STATS_TEST=postgresql://postgres@localhost:5432/fivb_stats_test

The public schema of that database is reinstalled from schema_stats.sql (fresh
install) and the tables are truncated before every test. Migration tests use
their own schemas (mig_*). Without DATABASE_URL_STATS_TEST everything is skipped.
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

# Test fixtures only (never seeded anywhere). Types, statuses and seasons mirror production.
# id: (season, title, type, status, gender, organizer_type, organizer_code)
TOURNAMENTS = {
    8983: (2026, "BPT Futures Songkhla - CANCELLED", 53, 0, 0, 1, "FIVB"),
    8984: (2026, "BPT Futures Songkhla - CANCELLED", 53, 0, 1, 1, "FIVB"),
    7642: (2024, "Olympic Games Paris 2024 - Beach Volleyball", 5, 7, 0, 1, "FIVB"),
    7643: (2024, "Olympic Games Paris 2024 - Beach Volleyball", 5, 7, 1, 1, "FIVB"),
    7709: (2024, "FIVB BVB U19 WCHS Shangluo", 27, 7, 0, 1, "FIVB"),
    7710: (2024, "FIVB BVB U19 WCHS Shangluo", 27, 7, 1, 1, "FIVB"),
    7575: (2024, "BPT The Finals Doha", 54, 8, 0, 1, "FIVB"),
    7576: (2024, "BPT The Finals Doha", 54, 8, 1, 1, "FIVB"),
    6930: (2023, "BPT Finals Doha 2023", 54, 8, 1, 1, "FIVB"),
    6931: (2023, "BPT Finals Doha 2023", 54, 8, 0, 1, "FIVB"),
    6790: (2023, "Beach Pro Tour Finals 2022", 54, 8, 0, 1, "FIVB"),
    6791: (2023, "Beach Pro Tour Finals 2022", 54, 8, 1, 1, "FIVB"),
    9001: (2025, "Elite16 Existing 2025 Correction", 51, 8, 0, 1, "FIVB"),
    9002: (2024, "Elite16 Unselected Neighbour", 51, 8, 0, 1, "FIVB"),
    8699: (2026, "2026 FISU World University Championship", 44, 7, 0, 1, "FIVB"),
    8700: (2026, "2026 FISU World University Championship", 44, 7, 1, 1, "FIVB"),
    9201: (2025, "Pro Tour Finals - cancelled", 54, 10, 0, 1, "FIVB"),
    9202: (2024, "Olympic Games - postponed", 5, 11, 1, 1, "FIVB"),
    8162: (2026, "FIVB BVB U18 WCHs The Hague", 14, 7, 0, 1, "FIVB"),
    8163: (2026, "FIVB BVB U18 WCHs The Hague", 14, 7, 1, 1, "FIVB"),
    9530: (2026, "2026 Youth Olympic Games", 43, 7, 0, 1, ""),
    9531: (2026, "2026 Youth Olympic Games", 43, 7, 1, 1, ""),
    4613: (2018, "2018 Youth Olympic Games", 43, 7, 0, 3, ""),
    4562: (2018, "ECVA YOG GIRL'S QUALIFICATION TOURNAMENT", 43, 7, 1, 2, "NORCECA"),
}
PARIS = [7642, 7643]
SHANGLUO = [7709, 7710]
DOHA = [6790, 6791, 6930, 6931, 7575, 7576]
FISU = [8699, 8700]   # no automatic rule: Ignore, label '44'
CANCELLED = [9201, 9202]
U18_WCH = [8162, 8163]
YOUTH_OLYMPICS = [9530, 9531, 4613]   # organizer_type 1 (2026) and 3 (2018)
YOG_QUALIFIER = 4562                  # type 43 too, but organised by a confederation
PRE_EXISTING_OVERRIDE = (9001, "Zonal", "2025 correction")
# Tournaments with a CZE team in the ranking and one match each (for export checks).
WITH_CZE_DATA = [7642, 7575, 8699, 8983, 9002]


def _require_db():
    if not TEST_DB_URL:
        pytest.skip("DATABASE_URL_STATS_TEST not set")


def run_sql_file(conn, path: Path, search_path: str | None = None) -> None:
    """Run a .sql file (it contains its own BEGIN/COMMIT) on an autocommit connection."""
    with conn.cursor() as cur:
        if search_path:
            cur.execute(f"SET search_path TO {search_path}")
        cur.execute(path.read_text(encoding="utf-8"))


@pytest.fixture(scope="session")
def schema():
    """Fresh install of schema_stats.sql in the public schema."""
    _require_db()
    import psycopg2

    conn = psycopg2.connect(TEST_DB_URL)
    conn.autocommit = True
    try:
        with conn.cursor() as cur:
            cur.execute("DROP VIEW IF EXISTS public.v_tournament_class")
            cur.execute("DROP TABLE IF EXISTS public.tournament, public.tournament_ranking, "
                        "public.beach_match, public.tournament_class_override CASCADE")
        run_sql_file(conn, REPO_DIR / "schema_stats.sql", "public")
    finally:
        conn.close()


def tournament_rows(changes=None):
    changes = changes or {}
    rows = []
    for no, (season, title, typ, st, g, org_type, org_code) in TOURNAMENTS.items():
        row = {
            "no_tournament": no, "no_event": no * 10, "code": f"T{no}", "status": st,
            "name": title, "title": title, "start_date": f"{season}-06-01",
            "start_date_qual": None, "start_date_main_draw": f"{season}-06-01",
            "gender": g, "type": typ, "season": season,
            "organizer_type": org_type, "organizer_code": org_code,
        }
        row.update(changes.get(no, {}))
        rows.append(row)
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

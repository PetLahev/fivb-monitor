"""migrations/stats/001_type_label_overrides.sql, 002_youth_world_champs.sql,
003_youth_olympic_games.sql and their rollbacks.

Each test works in its own PostgreSQL schemas (mig_*), so the public schema used by
the API tests is not touched. The pre-migration schema is the schema_stats.sql
deployed before issue #3 (fixtures/schema_stats_before_issue3.sql).
"""
from __future__ import annotations

import psycopg2
import psycopg2.errors
import psycopg2.extras
import pytest

from conftest import REPO_DIR, TEST_DB_URL, _require_db, run_sql_file

OLD_SCHEMA = REPO_DIR / "stats" / "tests" / "fixtures" / "schema_stats_before_issue3.sql"
NEW_SCHEMA = REPO_DIR / "schema_stats.sql"
MIGRATION = REPO_DIR / "migrations" / "stats" / "001_type_label_overrides.sql"
ROLLBACK = REPO_DIR / "migrations" / "stats" / "001_type_label_overrides_rollback.sql"
MIGRATION_002 = REPO_DIR / "migrations" / "stats" / "002_youth_world_champs.sql"
ROLLBACK_002 = REPO_DIR / "migrations" / "stats" / "002_youth_world_champs_rollback.sql"
MIGRATION_003 = REPO_DIR / "migrations" / "stats" / "003_youth_olympic_games.sql"
ROLLBACK_003 = REPO_DIR / "migrations" / "stats" / "003_youth_olympic_games_rollback.sql"

# Populated installation before the migration: classification overrides with notes,
# including one that matches the new automatic default (it must not be removed).
SEED_TOURNAMENTS = [
    # no, season, title, type, status
    (7642, 2024, "Olympic Games Paris 2024 - Beach Volleyball", 5, 7),
    (7575, 2024, "BPT The Finals Doha", 54, 8),
    (6930, 2023, "BPT Finals Doha 2023", 54, 8),
    (7709, 2024, "FIVB BVB U19 WCHS Shangluo", 27, 7),
    (9001, 2025, "Elite16", 51, 8),
    (9201, 2025, "Pro Tour Finals - cancelled", 54, 10),
    (8162, 2026, "FIVB BVB U18 WCHs The Hague", 14, 7),
    (9530, 2026, "2026 Youth Olympic Games", 43, 7),
]
SEED_OVERRIDES = [
    (7642, "Zonal", "conflicting manual override", "2025-10-01T08:00:00+00"),
    (7575, "Core", "matches the new default", "2025-10-02T08:00:00+00"),
    (9001, "Zonal", None, "2025-10-03T08:00:00+00"),
]


@pytest.fixture()
def conn():
    _require_db()
    c = psycopg2.connect(TEST_DB_URL, cursor_factory=psycopg2.extras.DictCursor)
    c.autocommit = True
    schemas = ("mig_old", "mig_fresh", "mig_reference_old")
    with c.cursor() as cur:
        for s in schemas:
            cur.execute(f"DROP SCHEMA IF EXISTS {s} CASCADE")
            cur.execute(f"CREATE SCHEMA {s}")
    yield c
    with c.cursor() as cur:
        for s in schemas:
            cur.execute(f"DROP SCHEMA IF EXISTS {s} CASCADE")
    c.close()


def use(conn, schema):
    with conn.cursor() as cur:
        cur.execute(f"SET search_path TO {schema}")


def seed(conn, schema):
    use(conn, schema)
    with conn.cursor() as cur:
        for no, season, title, typ, st in SEED_TOURNAMENTS:
            cur.execute(
                "INSERT INTO tournament (no_tournament, season, name, title, type, status, gender, organizer_type, organizer_code) "
                "VALUES (%s, %s, %s, %s, %s, %s, 0, 1, 'FIVB')",
                (no, season, title, title, typ, st),
            )
        for no, intl, note, ts in SEED_OVERRIDES:
            cur.execute(
                "INSERT INTO tournament_class_override (no_tournament, international, note, updated_at) VALUES (%s, %s, %s, %s)",
                (no, intl, note, ts),
            )


def override_rows(conn, schema):
    use(conn, schema)
    with conn.cursor() as cur:
        cur.execute("SELECT * FROM tournament_class_override ORDER BY no_tournament")
        return [dict(r) for r in cur.fetchall()]


def effective(conn, schema):
    use(conn, schema)
    with conn.cursor() as cur:
        cur.execute("SELECT no_tournament, international, type_label FROM v_tournament_class ORDER BY 1")
        return {r[0]: (r[1], r[2]) for r in cur.fetchall()}


def shape(conn, schema):
    """Table columns, constraints and the view definition/columns of one schema."""
    use(conn, schema)
    with conn.cursor() as cur:
        cur.execute(
            "SELECT column_name, data_type, is_nullable, column_default FROM information_schema.columns "
            "WHERE table_schema = %s AND table_name = 'tournament_class_override'", (schema,))
        columns = sorted(tuple(r) for r in cur.fetchall())
        cur.execute(
            "SELECT conname, pg_get_constraintdef(oid) FROM pg_constraint "
            "WHERE conrelid = %s::regclass ORDER BY conname", (f"{schema}.tournament_class_override",))
        constraints = [tuple(r) for r in cur.fetchall()]
        cur.execute("SELECT pg_get_viewdef('v_tournament_class'::regclass, true)")
        viewdef = cur.fetchone()[0]
        cur.execute(
            "SELECT column_name, data_type FROM information_schema.columns "
            "WHERE table_schema = %s AND table_name = 'v_tournament_class' ORDER BY ordinal_position", (schema,))
        view_columns = [tuple(r) for r in cur.fetchall()]
    return {"columns": columns, "constraints": constraints, "viewdef": viewdef, "view_columns": view_columns}


def test_migration_twice_on_populated_install_preserves_corrections_and_matches_fresh_schema(conn):
    run_sql_file(conn, OLD_SCHEMA, "mig_old")
    seed(conn, "mig_old")
    rows_before = override_rows(conn, "mig_old")
    assert effective(conn, "mig_old")[7575] == ("Core", "54")         # old view: no label for 54

    run_sql_file(conn, MIGRATION, "mig_old")
    first = shape(conn, "mig_old")
    rows_after = override_rows(conn, "mig_old")
    run_sql_file(conn, MIGRATION, "mig_old")                          # repeatable
    assert shape(conn, "mig_old") == first
    assert override_rows(conn, "mig_old") == rows_after

    # Existing corrections, notes and timestamps are kept; the new field is empty.
    assert [{k: v for k, v in r.items() if k != "type_label"} for r in rows_after] == rows_before
    assert all(r["type_label"] is None for r in rows_after)
    assert len(rows_after) == 3                                       # 7575 kept although it equals the default

    eff = effective(conn, "mig_old")
    assert eff[7642] == ("Zonal", "Olympic Games")                    # manual precedence over new default
    assert eff[7575] == ("Core", "Pro Tour – Finals")
    assert eff[6930] == ("Core", "Pro Tour – Finals")                 # new automatic default
    assert eff[9201] == ("Ignore", "Pro Tour – Finals")               # cancelled stays Ignore
    assert eff[7709] == ("Ignore", "Continental Championships U22")   # type 27 unchanged
    assert eff[8162] == ("Ignore", "14")                              # type 14 needs 002

    # 001 + 002 + 003 give the same result as a fresh install from schema_stats.sql.
    run_sql_file(conn, MIGRATION_002, "mig_old")
    run_sql_file(conn, MIGRATION_003, "mig_old")
    migrated = shape(conn, "mig_old")
    run_sql_file(conn, NEW_SCHEMA, "mig_fresh")
    fresh = shape(conn, "mig_fresh")
    assert migrated == fresh


def test_002_maps_youth_world_champs_and_rolls_back(conn):
    run_sql_file(conn, OLD_SCHEMA, "mig_old")
    seed(conn, "mig_old")
    run_sql_file(conn, MIGRATION, "mig_old")
    after_001 = shape(conn, "mig_old")
    eff_001 = effective(conn, "mig_old")
    rows = override_rows(conn, "mig_old")

    run_sql_file(conn, MIGRATION_002, "mig_old")
    first = shape(conn, "mig_old")
    run_sql_file(conn, MIGRATION_002, "mig_old")                      # repeatable
    assert shape(conn, "mig_old") == first
    assert first["view_columns"] == after_001["view_columns"]
    eff = effective(conn, "mig_old")
    assert eff[8162] == ("Core", "World Championships U18")
    assert eff[7709] == ("Core", "World Championships U19")
    changed = {8162, 7709}
    assert {k: v for k, v in eff.items() if k not in changed} == {k: v for k, v in eff_001.items() if k not in changed}
    assert override_rows(conn, "mig_old") == rows

    run_sql_file(conn, ROLLBACK_002, "mig_old")
    assert shape(conn, "mig_old") == after_001
    assert effective(conn, "mig_old") == eff_001
    assert override_rows(conn, "mig_old") == rows


def test_003_maps_youth_olympic_games_and_rolls_back(conn):
    run_sql_file(conn, OLD_SCHEMA, "mig_old")
    seed(conn, "mig_old")
    run_sql_file(conn, MIGRATION, "mig_old")
    run_sql_file(conn, MIGRATION_002, "mig_old")
    after_002 = shape(conn, "mig_old")
    eff_002 = effective(conn, "mig_old")
    rows = override_rows(conn, "mig_old")
    assert eff_002[9530] == ("Ignore", "43")

    run_sql_file(conn, MIGRATION_003, "mig_old")
    first = shape(conn, "mig_old")
    run_sql_file(conn, MIGRATION_003, "mig_old")                      # repeatable
    assert shape(conn, "mig_old") == first
    assert first["view_columns"] == after_002["view_columns"]
    assert effective(conn, "mig_old") == {**eff_002, 9530: ("Core", "Youth Olympic Games")}
    assert override_rows(conn, "mig_old") == rows

    run_sql_file(conn, ROLLBACK_003, "mig_old")
    assert shape(conn, "mig_old") == after_002
    assert effective(conn, "mig_old") == eff_002
    assert override_rows(conn, "mig_old") == rows


def test_migrated_install_accepts_label_only_rows_and_enforces_constraints(conn):
    run_sql_file(conn, OLD_SCHEMA, "mig_old")
    seed(conn, "mig_old")
    run_sql_file(conn, MIGRATION, "mig_old")
    with conn.cursor() as cur:
        cur.execute("INSERT INTO tournament_class_override (no_tournament, type_label) VALUES (7709, 'World Championships U19')")
        cur.execute("UPDATE tournament_class_override SET type_label = 'Doha Finals' WHERE no_tournament = 7575")
    assert effective(conn, "mig_old")[7709] == ("Ignore", "World Championships U19")
    assert effective(conn, "mig_old")[7575] == ("Core", "Doha Finals")
    for sql in [
        "INSERT INTO tournament_class_override (no_tournament) VALUES (6930)",
        "UPDATE tournament_class_override SET international = NULL WHERE no_tournament = 9001",
        "INSERT INTO tournament_class_override (no_tournament, type_label) VALUES (6930, ' padded')",
    ]:
        with pytest.raises(psycopg2.errors.CheckViolation):
            with conn.cursor() as cur:
                cur.execute(sql)


def test_rollback_restores_old_schema_and_keeps_classification_corrections(conn):
    run_sql_file(conn, OLD_SCHEMA, "mig_reference_old")
    reference_old = shape(conn, "mig_reference_old")

    run_sql_file(conn, OLD_SCHEMA, "mig_old")
    seed(conn, "mig_old")
    rows_before = override_rows(conn, "mig_old")
    run_sql_file(conn, MIGRATION, "mig_old")
    with conn.cursor() as cur:
        cur.execute("INSERT INTO tournament_class_override (no_tournament, type_label) VALUES (7709, 'World Championships U19')")
        cur.execute("UPDATE tournament_class_override SET type_label = 'Doha Finals' WHERE no_tournament = 7575")

    run_sql_file(conn, ROLLBACK, "mig_old")
    assert shape(conn, "mig_old") == reference_old
    assert override_rows(conn, "mig_old") == rows_before              # label-only row gone, others intact

    # Round trip: the migration applies again after a rollback.
    run_sql_file(conn, MIGRATION, "mig_old")
    assert effective(conn, "mig_old")[7642] == ("Zonal", "Olympic Games")

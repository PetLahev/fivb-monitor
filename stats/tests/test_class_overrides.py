"""Tournament classification overrides in /stats (issue #1)."""
from __future__ import annotations

import os
import subprocess
import sys

import pytest

from conftest import (
    ACCEPTANCE, ADMIN_USER, OTHERS, PRE_EXISTING_OVERRIDE, STATS_DIR, TEST_DB_URL, tournament_rows,
)


def effective(db, ids):
    with db.cursor() as cur:
        cur.execute("SELECT no_tournament, international FROM v_tournament_class WHERE no_tournament = ANY(%s)", (list(ids),))
        return {r["no_tournament"]: r["international"] for r in cur.fetchall()}


def overrides(db):
    with db.cursor() as cur:
        cur.execute("SELECT no_tournament, international, note, updated_at FROM tournament_class_override")
        return {r["no_tournament"]: dict(r) for r in cur.fetchall()}


def post(client, csrf, url, body):
    return client.post(url, json=body, headers=csrf)


# --- authentication and CSRF -------------------------------------------------

ROUTES = [
    ("GET", "/stats"), ("GET", "/stats/tournaments"), ("GET", "/stats/api/seasons"),
    ("GET", "/stats/api/tournaments"), ("POST", "/stats/api/overrides"),
    ("POST", "/stats/api/overrides/reset"), ("POST", "/stats/run"), ("GET", "/stats/status"),
    ("GET", "/stats/download"),
]


@pytest.mark.parametrize("method,url", ROUTES)
@pytest.mark.parametrize("auth", [None, (ADMIN_USER, "wrong")])
def test_unauthorized_access_is_rejected(client, db, method, url, auth):
    client.auth = auth
    resp = client.request(method, url, json={"ids": [7642], "international": "Core"} if method == "POST" else None)
    assert resp.status_code == 401
    assert overrides(db).keys() == {PRE_EXISTING_OVERRIDE[0]}


@pytest.mark.parametrize("headers", [
    {},
    {"X-CSRF-Token": "0" * 64},
])
@pytest.mark.parametrize("url,body", [
    ("/stats/api/overrides", {"ids": [7642], "international": "Core"}),
    ("/stats/api/overrides/reset", {"ids": [9001]}),
    ("/stats/run", {"year": 2024, "mode": "export"}),
])
def test_writes_without_valid_csrf_token_are_rejected(client, db, headers, url, body):
    resp = client.post(url, json=body, headers=headers)
    assert resp.status_code == 403
    assert "Obnovte stránku" in resp.json()["detail"]
    assert overrides(db)[9001]["international"] == "Zonal"
    assert 7642 not in overrides(db)


def test_foreign_origin_is_rejected_even_with_token(client, db, csrf):
    resp = client.post("/stats/api/overrides", json={"ids": [7642], "international": "Core"},
                       headers={**csrf, "Origin": "https://evil.example"})
    assert resp.status_code == 403
    assert 7642 not in overrides(db)
    same_origin = client.post("/stats/api/overrides", json={"ids": [7642], "international": "Core"},
                              headers={**csrf, "Origin": "http://testserver"})
    assert same_origin.status_code == 200


def test_pages_embed_csrf_token(client):
    for url in ("/stats", "/stats/tournaments"):
        resp = client.get(url)
        assert resp.status_code == 200
        assert "__CSRF_TOKEN__" not in resp.text
        assert resp.headers["cache-control"] == "no-store"


# --- validation -----------------------------------------------------------------

@pytest.mark.parametrize("body", [
    {"ids": [7642], "international": "Foo"},
    {"ids": [7642], "international": "core"},
    {"ids": [], "international": "Core"},
    {"ids": [0], "international": "Core"},
    {"ids": [7642], "international": "Core", "note": "x" * 1001},
    {"ids": [7642], "international": "Core", "extra": 1},
    {"ids": list(range(1, 202)), "international": "Core"},
])
def test_invalid_payload_writes_nothing(client, db, csrf, body):
    resp = post(client, csrf, "/stats/api/overrides", body)
    assert resp.status_code == 422
    assert overrides(db).keys() == {9001}


def test_missing_id_in_batch_rejects_whole_batch(client, db, csrf):
    resp = post(client, csrf, "/stats/api/overrides", {"ids": [7642, 999999, 7643, 888888], "international": "Core"})
    assert resp.status_code == 422
    detail = resp.json()["detail"]
    assert detail["missing_ids"] == [999999, 888888]
    assert "nic nebylo uloženo" in detail["message"]
    assert overrides(db).keys() == {9001}
    assert effective(db, [7642, 7643]) == {7642: "Ignore", 7643: "Ignore"}


# --- acceptance: the ten administrator corrections -------------------------------

def test_apply_all_ten_changes_independently(client, db, csrf):
    before_9001 = overrides(db)[9001]
    groups = [
        ([8983, 8984], "Ignore", "Futures cancelled"),
        ([7642, 7643], "Core", "Olympic Games"),
        ([7709, 7710], "Core", "U19 World Championships"),
        ([7575, 7576], "Core", "BPT The Finals Doha"),
        ([6930, 6931], "Core", "BPT Finals Doha 2023"),   # second Doha pair, separate request
    ]
    for ids, cls, note in groups:
        resp = post(client, csrf, "/stats/api/overrides", {"ids": ids, "international": cls, "note": note})
        assert resp.status_code == 200, resp.text
        items = {i["no_tournament"]: i for i in resp.json()["items"]}
        for no in ids:
            assert items[no]["old"] == ACCEPTANCE[no][5]
            assert items[no]["new"] == cls
            assert items[no]["note"] == note

    assert effective(db, ACCEPTANCE) == {no: v[6] for no, v in ACCEPTANCE.items()}
    # Unselected records and the existing 2025 correction are unchanged.
    assert overrides(db)[9001] == before_9001
    assert effective(db, OTHERS) == {9001: "Zonal", 9002: "Core"}
    assert 9002 not in overrides(db)


def test_doha_pairs_are_independent(client, db, csrf):
    assert post(client, csrf, "/stats/api/overrides", {"ids": [7575, 7576], "international": "Core"}).status_code == 200
    assert effective(db, [7575, 7576, 6930, 6931]) == {7575: "Core", 7576: "Core", 6930: "Ignore", 6931: "Ignore"}


def test_note_kept_when_blank_and_replaced_when_given(client, db, csrf):
    post(client, csrf, "/stats/api/overrides", {"ids": [7642], "international": "Core", "note": "first"})
    resp = post(client, csrf, "/stats/api/overrides", {"ids": [7642, 9001], "international": "Core", "note": "   "})
    items = {i["no_tournament"]: i for i in resp.json()["items"]}
    assert items[9001]["old"] == "Zonal" and items[9001]["old_note"] == "2025 correction"
    assert overrides(db)[7642]["note"] == "first"
    assert overrides(db)[9001]["note"] == "2025 correction"
    first_ts = overrides(db)[7642]["updated_at"]

    post(client, csrf, "/stats/api/overrides", {"ids": [7642], "international": "Zonal", "note": "second"})
    row = overrides(db)[7642]
    assert (row["international"], row["note"]) == ("Zonal", "second")
    assert row["updated_at"] >= first_ts


def test_repeated_tournament_import_preserves_overrides(client, db, csrf):
    import etl_tournaments

    post(client, csrf, "/stats/api/overrides", {"ids": [7642, 8983], "international": "Core"})
    post(client, csrf, "/stats/api/overrides", {"ids": [8983], "international": "Ignore"})
    rows = tournament_rows()
    for r in rows:
        r["name"] = r["name"] + " (re-imported)"
    db.autocommit = False
    with db:
        etl_tournaments.upsert_tournaments(db, rows)
    db.autocommit = True
    assert effective(db, [7642, 8983, 9001]) == {7642: "Core", 8983: "Ignore", 9001: "Zonal"}


def test_reset_restores_automatic_value_and_keeps_counterpart(client, db, csrf):
    post(client, csrf, "/stats/api/overrides", {"ids": [7575, 7576], "international": "Core"})
    resp = post(client, csrf, "/stats/api/overrides/reset", {"ids": [7575]})
    assert resp.status_code == 200, resp.text
    assert resp.json()["items"] == [{"no_tournament": 7575, "name": "BPT The Finals Doha", "old": "Core", "new": "Ignore"}]
    assert effective(db, [7575, 7576]) == {7575: "Ignore", 7576: "Core"}
    assert set(overrides(db)) == {7576, 9001}


def test_reset_without_override_rejects_whole_batch(client, db, csrf):
    post(client, csrf, "/stats/api/overrides", {"ids": [7575], "international": "Core"})
    resp = post(client, csrf, "/stats/api/overrides/reset", {"ids": [7575, 7576, 424242]})
    assert resp.status_code == 422
    assert resp.json()["detail"]["missing_ids"] == [7576, 424242]
    assert set(overrides(db)) == {7575, 9001}


# --- listing and filters ---------------------------------------------------------

def listing(client, **params):
    resp = client.get("/stats/api/tournaments", params=params)
    assert resp.status_code == 200, resp.text
    return resp.json()["items"]


def test_list_filters(client, db, csrf):
    post(client, csrf, "/stats/api/overrides", {"ids": [6930], "international": "Core", "note": "Doha"})

    assert client.get("/stats/api/seasons").json() == {"seasons": [2026, 2025, 2024, 2023]}
    assert {t["no_tournament"] for t in listing(client, season=2023)} == {7575, 7576, 6930, 6931}
    assert {t["no_tournament"] for t in listing(client, season=2023, international="Core")} == {6930}
    assert {t["no_tournament"] for t in listing(client, overridden="true")} == {6930, 9001}
    assert {t["no_tournament"] for t in listing(client, q="doha")} == {7575, 7576, 6930, 6931}
    assert {t["no_tournament"] for t in listing(client, q="7642")} == {7642}
    assert listing(client, q="100%") == []          # LIKE wildcards are escaped
    assert client.get("/stats/api/tournaments", params={"international": "Foo"}).status_code == 422

    row = {t["no_tournament"]: t for t in listing(client, season=2023)}[6930]
    assert row["is_override"] is True and row["note"] == "Doha" and row["international"] == "Core"
    assert row["gender"] == 1 and row["type"] == 54 and row["status"] == 8
    # Missing source data is visible per tournament.
    counts = {t["no_tournament"]: (t["ranking_count"], t["match_count"]) for t in listing(client)}
    assert counts[7575] == (2, 1) and counts[6930] == (0, 0)


# --- Excel export reflects overrides immediately -----------------------------

def run_export(tmp_path, name):
    out = tmp_path / name
    env = {**os.environ, "DATABASE_URL_STATS": TEST_DB_URL}
    subprocess.run(
        [sys.executable, str(STATS_DIR / "export_excel.py"), "--years", "2023,2024,2026", "--out", str(out)],
        cwd=str(tmp_path), env=env, check=True, capture_output=True,
    )
    from openpyxl import load_workbook

    wb = load_workbook(out, read_only=True)

    def sheet(name):
        rows = list(wb[name].iter_rows(values_only=True))
        return [dict(zip(rows[0], r)) for r in rows[1:]]

    return {s: sheet(s) for s in ("tournaments", "rankings", "cze_core_matches")}


def test_excel_export_reflects_overrides(client, db, csrf, tmp_path):
    before = run_export(tmp_path, "before.xlsx")
    assert {r["no_tournament"] for r in before["cze_core_matches"]} == {8983, 9002}

    post(client, csrf, "/stats/api/overrides", {"ids": [8983, 8984], "international": "Ignore"})
    post(client, csrf, "/stats/api/overrides", {"ids": [7642, 7643], "international": "Core"})
    post(client, csrf, "/stats/api/overrides", {"ids": [7575, 7576], "international": "Core"})

    after = run_export(tmp_path, "after.xlsx")
    t = {r["no_tournament"]: r["international"] for r in after["tournaments"]}
    assert t[8983] == t[8984] == "Ignore"
    assert t[7642] == t[7643] == t[7575] == t[7576] == "Core"
    assert t[6930] == t[6931] == "Ignore"           # not changed in this test
    assert t[9002] == "Core"
    r = {(row["no_tournament"], row["team_fed_code"]): row["international"] for row in after["rankings"]}
    assert r[(7642, "CZE")] == "Core" and r[(8983, "CZE")] == "Ignore"
    assert {row["no_tournament"] for row in after["cze_core_matches"]} == {7642, 7575, 9002}
    assert all(row["international"] == "Core" for row in after["cze_core_matches"])

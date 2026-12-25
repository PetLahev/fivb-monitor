"""Manual tournament corrections in /stats: classification and type_label (issues #1 and #3)."""
from __future__ import annotations

import os
import subprocess
import sys

import pytest

from conftest import (
    ADMIN_USER, CANCELLED, DOHA, FISU, PARIS, PRE_EXISTING_OVERRIDE, SHANGLUO,
    STATS_DIR, TEST_DB_URL, TOURNAMENTS, U18_WCH, YOG_QUALIFIER, YOUTH_OLYMPICS, tournament_rows,
)

U19 = "World Championships U19"
LABEL = "World University Championships"   # manual label used for FISU


# --- helpers -------------------------------------------------------------------

def view(db, ids):
    """Effective state per ID: (international, type_label, international_overridden, type_label_overridden, type)."""
    with db.cursor() as cur:
        cur.execute(
            "SELECT no_tournament, international, type_label, international_overridden, type_label_overridden, type "
            "FROM v_tournament_class WHERE no_tournament = ANY(%s)", (list(ids),))
        return {r[0]: tuple(r[1:]) for r in cur.fetchall()}


def overrides(db):
    with db.cursor() as cur:
        cur.execute("SELECT no_tournament, international, type_label, note, updated_at FROM tournament_class_override")
        return {r["no_tournament"]: dict(r) for r in cur.fetchall()}


def change(action_value):
    if action_value is None:
        return {"action": "keep"}
    if action_value == "restore":
        return {"action": "restore"}
    return {"action": "set", "value": action_value}


def edit(client, csrf, ids, intl=None, label=None, note=None, expect=200):
    body = {"ids": ids, "international": change(intl), "type_label": change(label)}
    if note is not None:
        body["note"] = note
    resp = client.post("/stats/api/overrides", json=body, headers=csrf)
    assert resp.status_code == expect, resp.text
    return resp.json()


def baseline(db):
    """Everything that must stay untouched by tests that only edit specific IDs."""
    return view(db, TOURNAMENTS), overrides(db)


# --- authentication and CSRF -------------------------------------------------

ROUTES = [
    ("GET", "/stats"), ("GET", "/stats/tournaments"), ("GET", "/stats/api/seasons"),
    ("GET", "/stats/api/tournaments"), ("POST", "/stats/api/overrides"),
    ("POST", "/stats/api/overrides/reset"), ("POST", "/stats/run"), ("GET", "/stats/status"),
    ("GET", "/stats/download"),
]
WRITE_BODY = {"ids": SHANGLUO, "international": {"action": "set", "value": "Core"},
              "type_label": {"action": "set", "value": U19}}


@pytest.mark.parametrize("method,url", ROUTES)
@pytest.mark.parametrize("auth", [None, (ADMIN_USER, "wrong")])
def test_unauthorized_access_is_rejected(client, db, method, url, auth):
    before = baseline(db)
    client.auth = auth
    resp = client.request(method, url, json=WRITE_BODY if method == "POST" else None)
    assert resp.status_code == 401
    assert baseline(db) == before


@pytest.mark.parametrize("headers", [{}, {"X-CSRF-Token": "0" * 64}])
@pytest.mark.parametrize("url,body", [
    ("/stats/api/overrides", WRITE_BODY),
    ("/stats/api/overrides/reset", {"ids": [9001]}),
    ("/stats/run", {"year": 2024, "mode": "export"}),
])
def test_writes_without_valid_csrf_token_are_rejected(client, db, headers, url, body):
    before = baseline(db)
    resp = client.post(url, json=body, headers=headers)
    assert resp.status_code == 403
    assert "Obnovte stránku" in resp.json()["detail"]
    assert baseline(db) == before


def test_foreign_origin_is_rejected_even_with_token(client, db, csrf):
    before = baseline(db)
    resp = client.post("/stats/api/overrides", json=WRITE_BODY, headers={**csrf, "Origin": "https://evil.example"})
    assert resp.status_code == 403
    assert baseline(db) == before
    same_origin = client.post("/stats/api/overrides", json=WRITE_BODY, headers={**csrf, "Origin": "http://testserver"})
    assert same_origin.status_code == 200


def test_pages_embed_csrf_token(client):
    for url in ("/stats", "/stats/tournaments"):
        resp = client.get(url)
        assert resp.status_code == 200
        assert "__CSRF_TOKEN__" not in resp.text
        assert resp.headers["cache-control"] == "no-store"


# --- validation (atomic: nothing written) ------------------------------------------

@pytest.mark.parametrize("body", [
    {"ids": [7709], "international": {"action": "set", "value": "Foo"}},
    {"ids": [7709], "international": "core"},
    {"ids": [7709], "international": {"action": "set"}},                       # set without value
    {"ids": [7709], "international": {"action": "keep", "value": "Core"}},     # value without set
    {"ids": [7709], "international": {"action": "freeze"}},
    {"ids": [7709]},                                                           # nothing to do
    {"ids": [7709], "international": {"action": "keep"}, "type_label": {"action": "keep"}},
    {"ids": [7709], "type_label": {"action": "set", "value": ""}},
    {"ids": [7709], "type_label": {"action": "set", "value": "   "}},
    {"ids": [7709], "type_label": {"action": "set", "value": "x" * 101}},
    {"ids": [7709], "type_label": {"action": "set", "value": "World\nChampionships"}},
    {"ids": [7709], "type_label": {"action": "set", "value": "World\tChampionships"}},
    {"ids": [7709], "type_label": {"action": "set", "value": "World\u200bChampionships"}},  # zero-width space
    {"ids": [7709], "type_label": {"action": "set", "value": 19}},
    {"ids": [], "international": "Core"},
    {"ids": [0], "international": "Core"},
    {"ids": list(range(1, 202)), "international": "Core"},
    {"ids": [7709], "international": "Core", "note": "x" * 1001},
    {"ids": [7709], "international": "Core", "extra": 1},
])
def test_invalid_payload_writes_nothing(client, db, csrf, body):
    before = baseline(db)
    resp = client.post("/stats/api/overrides", json=body, headers=csrf)
    assert resp.status_code == 422, resp.text
    assert baseline(db) == before


def test_label_whitespace_is_normalised(client, db, csrf):
    edit(client, csrf, [8699], label="  World   University  Championships ")
    assert overrides(db)[8699]["type_label"] == LABEL


def test_label_at_maximum_length_is_accepted(client, db, csrf):
    edit(client, csrf, [7709], label="x" * 100)
    assert view(db, [7709])[7709][1] == "x" * 100


def test_mixed_batch_with_unknown_id_rejects_everything(client, db, csrf):
    before = baseline(db)
    resp = client.post("/stats/api/overrides", headers=csrf, json={
        "ids": [7709, 999999, 7710, 888888],
        "international": {"action": "set", "value": "Core"},
        "type_label": {"action": "set", "value": U19},
    })
    assert resp.status_code == 422
    detail = resp.json()["detail"]
    assert detail["missing_ids"] == [999999, 888888]
    assert "nic nebylo uloženo" in detail["message"]
    assert baseline(db) == before


def test_database_rejects_invalid_rows_directly(db):
    import psycopg2

    for sql in [
        "INSERT INTO tournament_class_override (no_tournament) VALUES (7709)",                       # nothing set
        "INSERT INTO tournament_class_override (no_tournament, type_label) VALUES (7709, ' x')",     # untrimmed
        "INSERT INTO tournament_class_override (no_tournament, type_label) VALUES (7709, '')",
        f"INSERT INTO tournament_class_override (no_tournament, type_label) VALUES (7709, '{'x' * 101}')",
        "INSERT INTO tournament_class_override (no_tournament, type_label) VALUES (7709, E'a\\nb')",
        "INSERT INTO tournament_class_override (no_tournament, international) VALUES (7709, 'core')",
    ]:
        with pytest.raises(psycopg2.errors.CheckViolation):
            with db.cursor() as cur:
                cur.execute(sql)


# --- automatic defaults (issue #3) ----------------------------------------------

def test_defaults_for_olympic_games_and_pro_tour_finals(db):
    assert overrides(db).keys() == {9001}
    state = view(db, PARIS + DOHA)
    for no in PARIS:
        assert state[no] == ("Core", "Olympic Games", False, False, 5)
    for no in DOHA:
        assert state[no] == ("Core", "Pro Tour – Finals", False, False, 54)


def test_type_without_rule_stays_ignored(db):
    state = view(db, FISU)
    for no in FISU:
        assert state[no] == ("Ignore", "44", False, False, 44)


def test_default_for_u18_world_championships(db):
    state = view(db, U18_WCH)
    for no in U18_WCH:
        assert state[no] == ("Core", "World Championships U18", False, False, 14)


def test_default_for_youth_olympic_games_but_not_qualifiers(db):
    state = view(db, YOUTH_OLYMPICS + [YOG_QUALIFIER])
    for no in YOUTH_OLYMPICS:
        assert state[no] == ("Core", "Youth Olympic Games", False, False, 43)
    assert state[YOG_QUALIFIER] == ("Ignore", "Youth Olympic Games", False, False, 43)


def test_cancelled_and_postponed_stay_ignored(db):
    state = view(db, CANCELLED)
    assert state[9201] == ("Ignore", "Pro Tour – Finals", False, False, 54)
    assert state[9202] == ("Ignore", "Olympic Games", False, False, 5)


def test_default_for_u19_world_championships(db):
    # FIVB-organised (not CEV): Core by type alone, no manual correction needed any more.
    state = view(db, SHANGLUO)
    for no in SHANGLUO:
        assert state[no] == ("Core", U19, False, False, 27)


def test_conflicting_manual_override_wins_over_new_default(client, db, csrf):
    edit(client, csrf, [7642], intl="Zonal", note="not an international event for us")
    edit(client, csrf, [7575], label="BPT Finals")
    state = view(db, [7642, 7643, 7575, 7576])
    assert state[7642] == ("Zonal", "Olympic Games", True, False, 5)
    assert state[7643] == ("Core", "Olympic Games", False, False, 5)
    assert state[7575] == ("Core", "BPT Finals", False, True, 54)
    assert state[7576] == ("Core", "Pro Tour – Finals", False, False, 54)


def test_manual_override_on_cancelled_event(client, db, csrf):
    edit(client, csrf, [9201], intl="Core")
    assert view(db, [9201])[9201][:3] == ("Core", "Pro Tour – Finals", True)
    edit(client, csrf, [9201], intl="restore")
    assert view(db, [9201])[9201][:3] == ("Ignore", "Pro Tour – Finals", False)


# --- FISU: classification and label together (issue #3) ------------------------

def test_fisu_core_and_label_keeps_type_44(client, db, csrf):
    before_views, before_rows = baseline(db)
    result = edit(client, csrf, FISU, intl="Core", label=LABEL, note="FISU World University Championships")
    assert result["count"] == 2
    for item in result["items"]:
        assert item["old"]["international"] == "Ignore" and item["new"]["international"] == "Core"
        assert item["old"]["type_label"] == "44" and item["new"]["type_label"] == LABEL
        assert item["type"] == 44

    state = view(db, TOURNAMENTS)
    for no in FISU:
        assert state[no] == ("Core", LABEL, True, True, 44)
    with db.cursor() as cur:
        cur.execute("SELECT no_tournament, type FROM tournament WHERE no_tournament = ANY(%s)", (FISU,))
        assert {r[0]: r[1] for r in cur.fetchall()} == {8699: 44, 8700: 44}
    # Every other row is unchanged.
    for no in TOURNAMENTS:
        if no not in FISU:
            assert state[no] == before_views[no], no
    assert {k: v for k, v in overrides(db).items() if k not in FISU} == before_rows


# --- independent fields, both orders -------------------------------------------------

def test_label_first_then_classification_and_restore_in_order(client, db, csrf):
    auto = view(db, [8699])[8699]
    edit(client, csrf, [8699], label=LABEL, note="label first")
    assert view(db, [8699])[8699] == ("Ignore", LABEL, False, True, 44)
    assert overrides(db)[8699]["international"] is None          # automatic classification not frozen

    edit(client, csrf, [8699], intl="Core")
    assert view(db, [8699])[8699] == ("Core", LABEL, True, True, 44)
    assert overrides(db)[8699]["note"] == "label first"

    edit(client, csrf, [8699], label="restore")
    assert view(db, [8699])[8699] == ("Core", auto[1], True, False, 44)
    assert overrides(db)[8699]["note"] == "label first"

    edit(client, csrf, [8699], intl="restore")
    assert view(db, [8699])[8699] == auto
    assert 8699 not in overrides(db)                             # nothing left: row and note removed


def test_classification_first_then_label_and_restore_in_other_order(client, db, csrf):
    auto = view(db, [8700])[8700]
    edit(client, csrf, [8700], intl="Core", note="class first")
    assert view(db, [8700])[8700] == ("Core", auto[1], True, False, 44)
    assert overrides(db)[8700]["type_label"] is None

    edit(client, csrf, [8700], label=LABEL)
    assert view(db, [8700])[8700] == ("Core", LABEL, True, True, 44)

    edit(client, csrf, [8700], intl="restore")
    assert view(db, [8700])[8700] == (auto[0], LABEL, False, True, 44)
    assert overrides(db)[8700]["note"] == "class first"

    edit(client, csrf, [8700], label="restore")
    assert view(db, [8700])[8700] == auto
    assert 8700 not in overrides(db)


def test_label_only_follows_later_automatic_changes(client, db, csrf):
    import etl_tournaments

    edit(client, csrf, [7575], label="BPT Finals")
    assert view(db, [7575])[7575][:2] == ("Core", "BPT Finals")
    # VIS later cancels the event: the automatic classification must follow (it was never frozen).
    db.autocommit = False
    with db:
        etl_tournaments.upsert_tournaments(db, tournament_rows({7575: {"status": 10}}))
    db.autocommit = True
    assert view(db, [7575])[7575][:4] == ("Ignore", "BPT Finals", False, True)


def test_pre_existing_override_fields_edited_independently(client, db, csrf):
    no, intl, note = PRE_EXISTING_OVERRIDE
    edit(client, csrf, [no], label="Elite16 (manual)")
    row = overrides(db)[no]
    assert (row["international"], row["type_label"], row["note"]) == (intl, "Elite16 (manual)", note)

    edit(client, csrf, [no], intl="restore")
    row = overrides(db)[no]
    assert (row["international"], row["type_label"], row["note"]) == (None, "Elite16 (manual)", note)
    assert view(db, [no])[no][:4] == ("Core", "Elite16 (manual)", False, True)

    edit(client, csrf, [no], label="restore")
    assert no not in overrides(db)
    assert view(db, [no])[no][:4] == ("Core", "Pro Tour – Elite", False, False)


def test_restore_one_gender_independently(client, db, csrf):
    edit(client, csrf, FISU, intl="Core", label=LABEL)
    edit(client, csrf, [8699], intl="restore", label="restore")
    state = view(db, FISU)
    assert state[8699] == ("Ignore", "44", False, False, 44)
    assert state[8700] == ("Core", LABEL, True, True, 44)


def test_batch_with_mixed_existing_overrides(client, db, csrf):
    edit(client, csrf, [7642], intl="Zonal", note="keep me")
    result = edit(client, csrf, [7642, 7643, 9001], label="Olympics")
    assert result["count"] == 3
    state = view(db, [7642, 7643, 9001])
    assert state[7642][:4] == ("Zonal", "Olympics", True, True)
    assert state[7643][:4] == ("Core", "Olympics", False, True)
    assert state[9001][:4] == ("Zonal", "Olympics", True, True)
    rows = overrides(db)
    assert rows[7642]["note"] == "keep me" and rows[9001]["note"] == "2025 correction" and rows[7643]["note"] is None


def test_restore_field_without_override_is_a_no_op(client, db, csrf):
    before = baseline(db)
    result = edit(client, csrf, [7642, 7643], label="restore")
    assert result["count"] == 0 and not any(i["changed"] for i in result["items"])
    assert baseline(db) == before


def test_note_kept_when_blank_replaced_when_given_and_timestamp_only_on_change(client, db, csrf):
    edit(client, csrf, [8699], intl="Core", note="first")
    edit(client, csrf, [8699, 9001], label=LABEL, note="   ")
    rows = overrides(db)
    assert rows[8699]["note"] == "first" and rows[9001]["note"] == "2025 correction"

    ts = overrides(db)[8699]["updated_at"]
    same = edit(client, csrf, [8699], intl="Core", label=LABEL)          # identical values
    assert same["count"] == 0 and overrides(db)[8699]["updated_at"] == ts

    edit(client, csrf, [8699], label="University Worlds", note="second")
    row = overrides(db)[8699]
    assert (row["international"], row["type_label"], row["note"]) == ("Core", "University Worlds", "second")
    assert row["updated_at"] > ts


def test_shorthand_classification_from_issue_1_still_works(client, db, csrf):
    resp = client.post("/stats/api/overrides", headers=csrf, json={"ids": [8983, 8984], "international": "Ignore"})
    assert resp.status_code == 200
    assert view(db, [8983, 8984]) == {8983: ("Ignore", "Pro Tour –  Futures", True, False, 53),
                                      8984: ("Ignore", "Pro Tour –  Futures", True, False, 53)}


def test_reset_endpoint_restores_both_fields(client, db, csrf):
    edit(client, csrf, FISU, intl="Core", label=LABEL)
    resp = client.post("/stats/api/overrides/reset", json={"ids": [8699]}, headers=csrf)
    assert resp.status_code == 200, resp.text
    assert view(db, FISU)[8699] == ("Ignore", "44", False, False, 44)
    assert set(overrides(db)) == {8700, 9001}


def test_reset_endpoint_without_override_rejects_whole_batch(client, db, csrf):
    edit(client, csrf, [8699], label=LABEL)
    resp = client.post("/stats/api/overrides/reset", json={"ids": [8699, 8700]}, headers=csrf)
    assert resp.status_code == 422
    assert resp.json()["detail"]["missing_ids"] == [8700]
    assert overrides(db)[8699]["type_label"] == LABEL


def test_repeated_tournament_import_preserves_both_kinds_of_corrections(client, db, csrf):
    import etl_tournaments

    edit(client, csrf, FISU, intl="Core", label=LABEL)
    edit(client, csrf, [7575], label="BPT Finals")
    edit(client, csrf, [8983], intl="Ignore")
    renamed = {no: {"name": TOURNAMENTS[no][1] + " (re-imported)"} for no in TOURNAMENTS}
    for _ in range(2):
        db.autocommit = False
        with db:
            etl_tournaments.upsert_tournaments(db, tournament_rows(renamed))
        db.autocommit = True
    state = view(db, [8699, 8700, 7575, 8983, 9001])
    assert state[8699] == state[8700] == ("Core", LABEL, True, True, 44)
    assert state[7575][:4] == ("Core", "BPT Finals", False, True)
    assert state[8983][:3] == ("Ignore", "Pro Tour –  Futures", True)
    assert state[9001][:3] == ("Zonal", "Pro Tour – Elite", True)


# --- listing and filters ---------------------------------------------------------

def listing(client, **params):
    resp = client.get("/stats/api/tournaments", params=params)
    assert resp.status_code == 200, resp.text
    return {t["no_tournament"]: t for t in resp.json()["items"]}


def test_list_shows_type_label_and_separate_manual_indicators(client, db, csrf):
    edit(client, csrf, [8699], label=LABEL, note="label only")
    edit(client, csrf, [7642], intl="Zonal")
    rows = listing(client, season=2026)
    t = rows[8699]
    assert (t["type"], t["type_label"], t["type_label_auto"], t["type_label_overridden"]) == (44, LABEL, "44", True)
    assert (t["international"], t["international_auto"], t["international_overridden"]) == ("Ignore", "Ignore", False)
    assert (t["override_international"], t["override_type_label"], t["note"], t["is_override"]) == (None, LABEL, "label only", True)
    p = listing(client, season=2024)[7642]
    assert (p["international"], p["international_auto"], p["international_overridden"], p["type_label_overridden"]) == ("Zonal", "Core", True, False)


def test_list_filters(client, db, csrf):
    edit(client, csrf, [8699], label=LABEL)            # label only
    edit(client, csrf, [6930], intl="Ignore")        # classification only

    assert client.get("/stats/api/seasons").json() == {"seasons": [2026, 2025, 2024, 2023, 2018]}
    assert set(listing(client, overridden="true")) == {8699, 6930, 9001}
    assert set(listing(client, season=2023, international="Core")) == {6931, 6790, 6791}
    assert set(listing(client, q="doha")) == {6930, 6931, 7575, 7576}
    assert set(listing(client, q="7642")) == {7642}
    assert set(listing(client, q="FISU")) == {8699, 8700}           # via title
    assert set(listing(client, q="world university championships")) == {8699}   # label only ("Championship" in title)
    assert listing(client, q="100%") == {}                           # LIKE wildcards are escaped
    assert client.get("/stats/api/tournaments", params={"international": "Foo"}).status_code == 422
    counts = {no: (t["ranking_count"], t["match_count"]) for no, t in listing(client).items()}
    assert counts[7575] == (2, 1) and counts[6930] == (0, 0)


# --- Excel export reflects corrections immediately -----------------------------

def run_export(tmp_path, name):
    out = tmp_path / name
    env = {**os.environ, "DATABASE_URL_STATS": TEST_DB_URL}
    subprocess.run(
        [sys.executable, str(STATS_DIR / "export_excel.py"), "--years", "2023-2026", "--out", str(out)],
        cwd=str(tmp_path), env=env, check=True, capture_output=True,
    )
    from openpyxl import load_workbook

    wb = load_workbook(out)

    def sheet(name):
        ws = wb[name]
        header = [c.value for c in ws[1]]
        return [{h: c for h, c in zip(header, row)} for row in ws.iter_rows(min_row=2)]

    return {s: sheet(s) for s in ("tournaments", "rankings", "matches", "cze_core_matches")}


def values(rows, *cols):
    return [{c: r[c].value for c in cols} for r in rows]


def test_excel_export_reflects_defaults_and_corrections(client, db, csrf, tmp_path):
    before = run_export(tmp_path, "before.xlsx")
    t = {r["no_tournament"]: r for r in values(before["tournaments"], "no_tournament", "international", "type", "type_label")}
    assert t[7642]["international"] == "Core" and t[7642]["type_label"] == "Olympic Games"
    assert t[7575]["international"] == "Core" and t[7575]["type_label"] == "Pro Tour – Finals"
    assert {r["no_tournament"] for r in values(before["cze_core_matches"], "no_tournament")} == {7642, 7575, 8983, 9002}

    edit(client, csrf, FISU, intl="Core", label=LABEL)
    edit(client, csrf, [8983, 8984], intl="Ignore")
    edit(client, csrf, [9002], label='=HYPERLINK("http://example.invalid","x")')

    after = run_export(tmp_path, "after.xlsx")
    t = {r["no_tournament"]: r for r in values(after["tournaments"], "no_tournament", "international", "type", "type_label")}
    assert t[8699] == {"no_tournament": 8699, "international": "Core", "type": 44, "type_label": LABEL}
    assert t[8700]["type_label"] == LABEL and t[8700]["type"] == 44
    assert t[7709] == {"no_tournament": 7709, "international": "Core", "type": 27, "type_label": U19}   # default, no edit
    assert t[8983]["international"] == "Ignore"

    r = {(x["no_tournament"], x["team_fed_code"]): x for x in values(after["rankings"], "no_tournament", "team_fed_code", "international", "type_label")}
    assert r[(8699, "CZE")]["international"] == "Core" and r[(8699, "CZE")]["type_label"] == LABEL
    m = {x["no_tournament"]: x for x in values(after["matches"], "no_tournament", "type_label")}
    assert m[8699]["type_label"] == LABEL

    core = values(after["cze_core_matches"], "no_tournament", "international", "type_label")
    assert {x["no_tournament"] for x in core} == {7642, 7575, 8699, 9002}
    assert all(x["international"] == "Core" for x in core)
    assert {x["type_label"] for x in core if x["no_tournament"] == 8699} == {LABEL}

    # A label starting with "=" stays plain text, never a formula.
    cell = next(row["type_label"] for row in after["tournaments"] if row["no_tournament"].value == 9002)
    assert cell.data_type == "s"
    assert cell.value == '=HYPERLINK("http://example.invalid","x")'

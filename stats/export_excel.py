# stats/export_excel.py
from __future__ import annotations

import os
import re
import argparse
from typing import List, Tuple
from pathlib import Path
from dotenv import load_dotenv

import psycopg2
import psycopg2.extras
from openpyxl import Workbook
from openpyxl.utils import get_column_letter

load_dotenv(Path(__file__).resolve().parent.parent / ".env")

def parse_years_arg(years: str) -> List[int]:
    years = years.strip()
    if re.fullmatch(r"\d{4}", years):
        return [int(years)]
    if re.fullmatch(r"\d{4}\s*-\s*\d{4}", years):
        a, b = [int(x.strip()) for x in years.split("-")]
        if a > b:
            a, b = b, a
        return list(range(a, b + 1))
    if re.fullmatch(r"\d{4}(\s*,\s*\d{4})+", years):
        return [int(x.strip()) for x in years.split(",")]
    raise ValueError(f"Invalid --years value: {years}")


def get_db_conn():
    dsn = os.environ["DATABASE_URL_STATS"]
    return psycopg2.connect(dsn, cursor_factory=psycopg2.extras.DictCursor)


def set_header(ws, headers: List[str]):
    ws.append(headers)
    ws.freeze_panes = "A2"


def autosize_columns(ws, max_rows_scan: int = 2000):
    widths = {}
    row_count = 0
    for row in ws.iter_rows(values_only=True):
        row_count += 1
        if row_count > max_rows_scan:
            break
        for i, val in enumerate(row, start=1):
            if val is None:
                continue
            s = str(val)
            widths[i] = max(widths.get(i, 0), len(s))
    for i, w in widths.items():
        ws.column_dimensions[get_column_letter(i)].width = min(max(10, w + 2), 60)


def append_plain(ws, values: list):
    """Append a row; text is always stored as text (openpyxl would turn '=...' into a formula)."""
    ws.append(values)
    for col, value in enumerate(values, start=1):
        if isinstance(value, str) and value.startswith("="):
            ws.cell(row=ws.max_row, column=col).data_type = "s"


def write_query_in_chunks(cur, ws, sql: str, params: Tuple, chunk_size: int = 5000):
    cur.execute(sql, params)
    while True:
        rows = cur.fetchmany(chunk_size)
        if not rows:
            break
        for r in rows:
            append_plain(ws, list(r))


# --- SQL building blocks (shared CTEs) ---
WITH_BLOCK = """
WITH
t_base AS (
  SELECT
    v.*
  FROM v_tournament_class v
),

matches_enriched AS (
  SELECT
    m.*,
    tb.season,
    tb.code AS tournament_code,
    COALESCE(tb.title, tb.name) AS tournament_name,
    tb.type AS tournament_type,
    tb.type_label,
    tb.gender AS tournament_gender,
    tb.international,

    -- canonical team keys
    (LEAST(m.no_player_a1, m.no_player_a2)::text || '-' || GREATEST(m.no_player_a1, m.no_player_a2)::text) AS team_a_key,
    (LEAST(m.no_player_b1, m.no_player_b2)::text || '-' || GREATEST(m.no_player_b1, m.no_player_b2)::text) AS team_b_key,

    -- canonical display names (alphabetical parts around '/')
    (SELECT string_agg(p, '/' ORDER BY p) FROM unnest(string_to_array(m.team_a_name,'/')) AS p) AS team_a_display_name,
    (SELECT string_agg(p, '/' ORDER BY p) FROM unnest(string_to_array(m.team_b_name,'/')) AS p) AS team_b_display_name

  FROM beach_match m
  JOIN t_base tb ON tb.no_tournament = m.no_tournament
),

team_name_map AS (
  -- stable display name per team_key, pick min() to keep deterministic
  SELECT team_key, MIN(display_name) AS team_display_name
  FROM (
    SELECT team_a_key AS team_key, team_a_display_name AS display_name FROM matches_enriched
    UNION ALL
    SELECT team_b_key AS team_key, team_b_display_name AS display_name FROM matches_enriched
  ) x
  WHERE team_key IS NOT NULL AND display_name IS NOT NULL AND display_name <> ''
  GROUP BY team_key
),

rankings_enriched AS (
  SELECT
    tb.season,
    tb.no_tournament,
    tb.code AS tournament_code,
    COALESCE(tb.title, tb.name) AS tournament_name,
    tb.type AS tournament_type,
    tb.type_label,
    tb.gender AS tournament_gender,
    tb.international,

    r.no_team,
    r.position,
    r.rank,
    r.team_fed_code,
    r.team_name,
    r.earned_points_team,
    r.earnings_total_team,

    -- derive team_key by finding player ids from any match where this no_team appears (same tournament)
    (LEAST(x.p1, x.p2)::text || '-' || GREATEST(x.p1, x.p2)::text) AS team_key,

    -- canonical display from ranking text (fallback)
    (SELECT string_agg(p, '/' ORDER BY p) FROM unnest(string_to_array(r.team_name,'/')) AS p) AS team_display_name_from_ranking

  FROM tournament_ranking r
  JOIN t_base tb ON tb.no_tournament = r.no_tournament
  LEFT JOIN LATERAL (
    SELECT
      CASE
        WHEN m.no_team_a = r.no_team THEN m.no_player_a1
        WHEN m.no_team_b = r.no_team THEN m.no_player_b1
        ELSE NULL
      END AS p1,
      CASE
        WHEN m.no_team_a = r.no_team THEN m.no_player_a2
        WHEN m.no_team_b = r.no_team THEN m.no_player_b2
        ELSE NULL
      END AS p2
    FROM beach_match m
    WHERE m.no_tournament = r.no_tournament
      AND (m.no_team_a = r.no_team OR m.no_team_b = r.no_team)
      AND (
        (m.no_team_a = r.no_team AND m.no_player_a1 IS NOT NULL AND m.no_player_a2 IS NOT NULL)
        OR
        (m.no_team_b = r.no_team AND m.no_player_b1 IS NOT NULL AND m.no_player_b2 IS NOT NULL)
      )
    ORDER BY m.local_date NULLS LAST, m.local_time NULLS LAST, m.no_match
    LIMIT 1
  ) x ON TRUE
),

cze_teams_core AS (
  -- Czech teams that played on CORE tournaments (per year selection)
  SELECT DISTINCT
    re.season,
    re.no_tournament,
    re.team_key
  FROM rankings_enriched re
  WHERE re.team_fed_code = 'CZE'
    AND re.international = 'Core'
    AND re.team_key IS NOT NULL
)
"""


def main():
    ap = argparse.ArgumentParser(description="Export stats DB to Excel with Core/Zonal flag + team keys + CZE core matches.")
    ap.add_argument("--years", required=True, help="Example: 2025 or 2022,2023,2024 or 2022-2025")
    ap.add_argument("--out", required=True, help="Output xlsx path, e.g. cze_beach_2025.xlsx")
    ap.add_argument("--chunk-size", type=int, default=5000, help="DB fetch batch size")
    args = ap.parse_args()

    years = parse_years_arg(args.years)
    out_path = args.out

    wb = Workbook()

    ws_t = wb.active
    ws_t.title = "tournaments"
    ws_r = wb.create_sheet("rankings")
    ws_m = wb.create_sheet("matches")
    ws_c = wb.create_sheet("cze_core_matches")

    # --- headers ---
    set_header(ws_t, [
        "international",
        "season", "no_tournament", "no_event",
        "code", "status", "type", "type_label", "gender",
        "organizer_type", "organizer_code",
        "start_date", "start_date_qual", "start_date_main_draw",
        "name", "title"
    ])

    set_header(ws_r, [
        "international",
        "season", "no_tournament", "tournament_code", "tournament_name", "tournament_type", "type_label", "tournament_gender",
        "team_key", "team_display_name",
        "no_team", "position", "rank", "team_fed_code",
        "team_name",
        "earned_points_team", "earnings_total_team"
    ])

    set_header(ws_m, [
        "international",
        "season", "no_tournament", "tournament_code", "tournament_name", "tournament_type", "type_label", "tournament_gender",
        "no_match", "no_in_tournament", "local_date", "local_time",
        "round_phase", "round_code", "round_name", "round_bracket",
        "team_a_key", "team_a_display_name", "team_a_name", "no_team_a", "no_player_a1", "no_player_a2",
        "team_b_key", "team_b_display_name", "team_b_name", "no_team_b", "no_player_b1", "no_player_b2",
        "match_points_a", "match_points_b",
        "pts_a_set1", "pts_b_set1", "pts_a_set2", "pts_b_set2", "pts_a_set3", "pts_b_set3",
        "dur_set1", "dur_set2", "dur_set3",
        "court"
    ])

    set_header(ws_c, [
        "international",
        "season", "no_tournament", "tournament_code", "tournament_name", "tournament_type", "type_label", "tournament_gender",
        "no_match", "no_in_tournament", "local_date", "local_time",
        "round_phase", "round_code", "round_name", "round_bracket",
        "our_team_key", "our_team_name",
        "opp_team_key", "opp_team_name",
        "match_points_for", "match_points_against",
        "pts_for_set1", "pts_against_set1",
        "pts_for_set2", "pts_against_set2",
        "pts_for_set3", "pts_against_set3",
        "court",
        "cze_win"
    ])

    years_param = (years,)

    sql_tournaments = WITH_BLOCK + """
SELECT
  tb.international,
  tb.season,
  tb.no_tournament,
  tb.no_event,
  tb.code,
  tb.status,
  tb.type,
  tb.type_label,
  tb.gender,
  tb.organizer_type,
  tb.organizer_code,
  tb.start_date,
  tb.start_date_qual,
  tb.start_date_main_draw,
  tb.name,
  tb.title
FROM t_base tb
WHERE tb.season = ANY(%s)
ORDER BY tb.season, tb.start_date NULLS LAST, tb.no_tournament;
"""

    sql_rankings = WITH_BLOCK + """
SELECT
  re.international,
  re.season,
  re.no_tournament,
  re.tournament_code,
  re.tournament_name,
  re.tournament_type,
  re.type_label,
  re.tournament_gender,

  re.team_key,
  COALESCE(tnm.team_display_name, re.team_display_name_from_ranking, re.team_name) AS team_display_name,

  re.no_team,
  re.position,
  re.rank,
  re.team_fed_code,
  re.team_name,
  re.earned_points_team,
  re.earnings_total_team
FROM rankings_enriched re
LEFT JOIN team_name_map tnm ON tnm.team_key = re.team_key
WHERE re.season = ANY(%s)
ORDER BY re.season, re.no_tournament, re.rank NULLS LAST, re.position NULLS LAST;
"""

    sql_matches = WITH_BLOCK + """
SELECT
  me.international,
  me.season,
  me.no_tournament,
  me.tournament_code,
  me.tournament_name,
  me.tournament_type,
  me.type_label,
  me.tournament_gender,

  me.no_match,
  me.no_in_tournament,
  me.local_date,
  me.local_time,

  me.round_phase,
  me.round_code,
  me.round_name,
  me.round_bracket,

  me.team_a_key,
  COALESCE(tna.team_display_name, me.team_a_display_name, me.team_a_name) AS team_a_display_name,
  me.team_a_name,
  me.no_team_a,
  me.no_player_a1,
  me.no_player_a2,

  me.team_b_key,
  COALESCE(tnb.team_display_name, me.team_b_display_name, me.team_b_name) AS team_b_display_name,
  me.team_b_name,
  me.no_team_b,
  me.no_player_b1,
  me.no_player_b2,

  me.match_points_a,
  me.match_points_b,

  me.pts_a_set1,
  me.pts_b_set1,
  me.pts_a_set2,
  me.pts_b_set2,
  me.pts_a_set3,
  me.pts_b_set3,

  me.dur_set1,
  me.dur_set2,
  me.dur_set3,

  me.court
FROM matches_enriched me
LEFT JOIN team_name_map tna ON tna.team_key = me.team_a_key
LEFT JOIN team_name_map tnb ON tnb.team_key = me.team_b_key
WHERE me.season = ANY(%s)
ORDER BY me.season, me.no_tournament, me.local_date NULLS LAST, me.local_time NULLS LAST, me.no_match;
"""

    sql_cze_core_matches = WITH_BLOCK + """
SELECT
  'Core' AS international,
  me.season,
  me.no_tournament,
  me.tournament_code,
  me.tournament_name,
  me.tournament_type,
  me.type_label,
  me.tournament_gender,

  me.no_match,
  me.no_in_tournament,
  me.local_date,
  me.local_time,

  me.round_phase,
  me.round_code,
  me.round_name,
  me.round_bracket,

  -- our/opp keys & names
  CASE WHEN me.team_a_key = c.team_key THEN me.team_a_key ELSE me.team_b_key END AS our_team_key,
  CASE WHEN me.team_a_key = c.team_key THEN COALESCE(tna.team_display_name, me.team_a_display_name, me.team_a_name)
       ELSE COALESCE(tnb.team_display_name, me.team_b_display_name, me.team_b_name) END AS our_team_name,

  CASE WHEN me.team_a_key = c.team_key THEN me.team_b_key ELSE me.team_a_key END AS opp_team_key,
  CASE WHEN me.team_a_key = c.team_key THEN COALESCE(tnb.team_display_name, me.team_b_display_name, me.team_b_name)
       ELSE COALESCE(tna.team_display_name, me.team_a_display_name, me.team_a_name) END AS opp_team_name,

  -- match points swapped if our team was B
  CASE WHEN me.team_a_key = c.team_key THEN me.match_points_a ELSE me.match_points_b END AS match_points_for,
  CASE WHEN me.team_a_key = c.team_key THEN me.match_points_b ELSE me.match_points_a END AS match_points_against,

  -- set points swapped if our team was B
  CASE WHEN me.team_a_key = c.team_key THEN me.pts_a_set1 ELSE me.pts_b_set1 END AS pts_for_set1,
  CASE WHEN me.team_a_key = c.team_key THEN me.pts_b_set1 ELSE me.pts_a_set1 END AS pts_against_set1,

  CASE WHEN me.team_a_key = c.team_key THEN me.pts_a_set2 ELSE me.pts_b_set2 END AS pts_for_set2,
  CASE WHEN me.team_a_key = c.team_key THEN me.pts_b_set2 ELSE me.pts_a_set2 END AS pts_against_set2,

  CASE WHEN me.team_a_key = c.team_key THEN me.pts_a_set3 ELSE me.pts_b_set3 END AS pts_for_set3,
  CASE WHEN me.team_a_key = c.team_key THEN me.pts_b_set3 ELSE me.pts_a_set3 END AS pts_against_set3,

  me.court,

  -- CZE win flag: 1 win, 0 loss, -1 undefined/forfeit (0:0 or NULL)
  CASE
    WHEN
      (CASE WHEN me.team_a_key = c.team_key THEN me.match_points_a ELSE me.match_points_b END) IS NULL
      OR
      (CASE WHEN me.team_a_key = c.team_key THEN me.match_points_b ELSE me.match_points_a END) IS NULL
      OR
      (
        (CASE WHEN me.team_a_key = c.team_key THEN me.match_points_a ELSE me.match_points_b END) = 0
        AND
        (CASE WHEN me.team_a_key = c.team_key THEN me.match_points_b ELSE me.match_points_a END) = 0
      )
    THEN -1
    WHEN
      (CASE WHEN me.team_a_key = c.team_key THEN me.match_points_a ELSE me.match_points_b END)
      >
      (CASE WHEN me.team_a_key = c.team_key THEN me.match_points_b ELSE me.match_points_a END)
    THEN 1
    ELSE 0
  END AS cze_win

FROM matches_enriched me
JOIN cze_teams_core c
  ON c.season = me.season AND c.no_tournament = me.no_tournament
 AND (me.team_a_key = c.team_key OR me.team_b_key = c.team_key)
LEFT JOIN team_name_map tna ON tna.team_key = me.team_a_key
LEFT JOIN team_name_map tnb ON tnb.team_key = me.team_b_key
WHERE me.season = ANY(%s)
  AND me.international = 'Core'
ORDER BY
  me.season,
  our_team_key,
  me.no_tournament,
  me.local_date NULLS LAST,
  me.local_time NULLS LAST,
  me.no_match;
"""

    conn = get_db_conn()
    try:
        with conn.cursor() as cur:
            write_query_in_chunks(cur, ws_t, sql_tournaments, years_param, chunk_size=args.chunk_size)
            write_query_in_chunks(cur, ws_r, sql_rankings, years_param, chunk_size=args.chunk_size)
            write_query_in_chunks(cur, ws_m, sql_matches, years_param, chunk_size=args.chunk_size)
            write_query_in_chunks(cur, ws_c, sql_cze_core_matches, years_param, chunk_size=args.chunk_size)

        autosize_columns(ws_t)
        autosize_columns(ws_r)
        autosize_columns(ws_m)
        autosize_columns(ws_c)

        wb.save(out_path)
        print(f"Exported: {out_path}")

    finally:
        conn.close()


if __name__ == "__main__":
    main()
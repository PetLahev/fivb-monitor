# stats/etl_matches.py
from __future__ import annotations

import os
import re
import argparse
from datetime import datetime
from typing import List, Dict, Any, Optional
from pathlib import Path
from dotenv import load_dotenv

import psycopg2
import psycopg2.extras

from vis_client import VisClient
load_dotenv(Path(__file__).resolve().parent.parent / ".env")

MATCH_FIELDS = (
    "No NoInTournament LocalDate LocalTime "
    "TeamAName NoTeamA NoPlayerA1 NoPlayerA2 "
    "TeamBName NoTeamB NoPlayerB1 NoPlayerB2 "
    "Court MatchPointsA MatchPointsB "
    "PointsTeamASet1 PointsTeamBSet1 PointsTeamASet2 PointsTeamBSet2 PointsTeamASet3 PointsTeamBSet3 "
    "DurationSet1 DurationSet2 DurationSet3 "
    "RoundBracket RoundCode RoundName RoundPhase"
)

def log(msg: str):
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    print(f"[{ts}] {msg}")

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

def to_int(v: Optional[str]) -> Optional[int]:
    if v is None or v == "":
        return None
    try:
        return int(v)
    except ValueError:
        return None

def to_date(v: Optional[str]):
    if not v:
        return None
    try:
        # YYYY-MM-DD
        import datetime as dt
        return dt.date.fromisoformat(v)
    except ValueError:
        return None

def to_time(v: Optional[str]):
    if not v:
        return None
    try:
        import datetime as dt
        return dt.time.fromisoformat(v)
    except ValueError:
        return None

def get_db_conn():
    dsn = os.environ["DATABASE_URL_STATS"]
    return psycopg2.connect(dsn, cursor_factory=psycopg2.extras.DictCursor)

def fetch_tournaments_for_season(conn, season: int) -> List[int]:
    with conn.cursor() as cur:
        cur.execute("SELECT no_tournament FROM tournament WHERE season=%s ORDER BY no_tournament", (season,))
        return [int(r["no_tournament"]) for r in cur.fetchall()]

def fetch_tournaments_for_season_by_country_in_ranking(conn, season: int, country: str) -> List[int]:
    with conn.cursor() as cur:
        cur.execute("""
            SELECT DISTINCT t.no_tournament
            FROM tournament t
            JOIN tournament_ranking r ON r.no_tournament = t.no_tournament
            WHERE t.season = %s AND r.team_fed_code = %s
            ORDER BY t.no_tournament
        """, (season, country))
        return [int(r["no_tournament"]) for r in cur.fetchall()]

def build_request_matches(no_tournament: int) -> str:
    return f"""
<Requests>
  <Request Type='GetBeachMatchList' Fields='{MATCH_FIELDS}'>
    <Filter NoTournament='{no_tournament}'/>
  </Request>
</Requests>
""".strip()

def parse_matches(xml_text: str, no_tournament: int, client: VisClient) -> List[Dict[str, Any]]:
    els = client.parse_elements_by_suffix(xml_text, "BeachMatch")
    out: List[Dict[str, Any]] = []
    for el in els:
        no_match = to_int(client.attr(el, "No"))
        if not no_match:
            continue

        out.append({
            "no_match": no_match,
            "no_tournament": no_tournament,
            "no_in_tournament": to_int(client.attr(el, "NoInTournament")),
            "local_date": to_date(client.attr(el, "LocalDate")),
            "local_time": to_time(client.attr(el, "LocalTime")),

            "team_a_name": client.attr(el, "TeamAName"),
            "no_team_a": to_int(client.attr(el, "NoTeamA")),
            "no_player_a1": to_int(client.attr(el, "NoPlayerA1")),
            "no_player_a2": to_int(client.attr(el, "NoPlayerA2")),

            "team_b_name": client.attr(el, "TeamBName"),
            "no_team_b": to_int(client.attr(el, "NoTeamB")),
            "no_player_b1": to_int(client.attr(el, "NoPlayerB1")),
            "no_player_b2": to_int(client.attr(el, "NoPlayerB2")),

            "court": client.attr(el, "Court"),
            "match_points_a": to_int(client.attr(el, "MatchPointsA")),
            "match_points_b": to_int(client.attr(el, "MatchPointsB")),

            "pts_a_set1": to_int(client.attr(el, "PointsTeamASet1")),
            "pts_b_set1": to_int(client.attr(el, "PointsTeamBSet1")),
            "pts_a_set2": to_int(client.attr(el, "PointsTeamASet2")),
            "pts_b_set2": to_int(client.attr(el, "PointsTeamBSet2")),
            "pts_a_set3": to_int(client.attr(el, "PointsTeamASet3")),
            "pts_b_set3": to_int(client.attr(el, "PointsTeamBSet3")),

            "dur_set1": to_int(client.attr(el, "DurationSet1")),
            "dur_set2": to_int(client.attr(el, "DurationSet2")),
            "dur_set3": to_int(client.attr(el, "DurationSet3")),

            "round_bracket": client.attr(el, "RoundBracket"),
            "round_code": client.attr(el, "RoundCode"),
            "round_name": client.attr(el, "RoundName"),
            "round_phase": client.attr(el, "RoundPhase"),
        })
    return out

def replace_matches_for_season(conn, season: int, match_rows: List[Dict[str, Any]]):
    delete_sql = """
      DELETE FROM beach_match
      WHERE no_tournament IN (SELECT no_tournament FROM tournament WHERE season = %s)
    """

    insert_sql = """
      INSERT INTO beach_match(
        no_match, no_tournament, no_in_tournament, local_date, local_time,
        team_a_name, no_team_a, no_player_a1, no_player_a2,
        team_b_name, no_team_b, no_player_b1, no_player_b2,
        court, match_points_a, match_points_b,
        pts_a_set1, pts_b_set1, pts_a_set2, pts_b_set2, pts_a_set3, pts_b_set3,
        dur_set1, dur_set2, dur_set3,
        round_bracket, round_code, round_name, round_phase
      )
      VALUES (
        %(no_match)s, %(no_tournament)s, %(no_in_tournament)s, %(local_date)s, %(local_time)s,
        %(team_a_name)s, %(no_team_a)s, %(no_player_a1)s, %(no_player_a2)s,
        %(team_b_name)s, %(no_team_b)s, %(no_player_b1)s, %(no_player_b2)s,
        %(court)s, %(match_points_a)s, %(match_points_b)s,
        %(pts_a_set1)s, %(pts_b_set1)s, %(pts_a_set2)s, %(pts_b_set2)s, %(pts_a_set3)s, %(pts_b_set3)s,
        %(dur_set1)s, %(dur_set2)s, %(dur_set3)s,
        %(round_bracket)s, %(round_code)s, %(round_name)s, %(round_phase)s
      )
      ON CONFLICT (no_match) DO UPDATE SET
        no_tournament = EXCLUDED.no_tournament,
        no_in_tournament = EXCLUDED.no_in_tournament,
        local_date = EXCLUDED.local_date,
        local_time = EXCLUDED.local_time,
        team_a_name = EXCLUDED.team_a_name,
        no_team_a = EXCLUDED.no_team_a,
        no_player_a1 = EXCLUDED.no_player_a1,
        no_player_a2 = EXCLUDED.no_player_a2,
        team_b_name = EXCLUDED.team_b_name,
        no_team_b = EXCLUDED.no_team_b,
        no_player_b1 = EXCLUDED.no_player_b1,
        no_player_b2 = EXCLUDED.no_player_b2,
        court = EXCLUDED.court,
        match_points_a = EXCLUDED.match_points_a,
        match_points_b = EXCLUDED.match_points_b,
        pts_a_set1 = EXCLUDED.pts_a_set1,
        pts_b_set1 = EXCLUDED.pts_b_set1,
        pts_a_set2 = EXCLUDED.pts_a_set2,
        pts_b_set2 = EXCLUDED.pts_b_set2,
        pts_a_set3 = EXCLUDED.pts_a_set3,
        pts_b_set3 = EXCLUDED.pts_b_set3,
        dur_set1 = EXCLUDED.dur_set1,
        dur_set2 = EXCLUDED.dur_set2,
        dur_set3 = EXCLUDED.dur_set3,
        round_bracket = EXCLUDED.round_bracket,
        round_code = EXCLUDED.round_code,
        round_name = EXCLUDED.round_name,
        round_phase = EXCLUDED.round_phase,
        fetched_at = now()
    """

    with conn:
        with conn.cursor() as cur:
            cur.execute(delete_sql, (season,))
            if match_rows:
                psycopg2.extras.execute_batch(cur, insert_sql, match_rows, page_size=2000)

def replace_matches_for_tournament(conn, no_tournament: int, match_rows: List[Dict[str, Any]]):
    delete_sql = "DELETE FROM beach_match WHERE no_tournament = %s"

    insert_sql = """
      INSERT INTO beach_match(
        no_match, no_tournament, no_in_tournament, local_date, local_time,
        team_a_name, no_team_a, no_player_a1, no_player_a2,
        team_b_name, no_team_b, no_player_b1, no_player_b2,
        court, match_points_a, match_points_b,
        pts_a_set1, pts_b_set1, pts_a_set2, pts_b_set2, pts_a_set3, pts_b_set3,
        dur_set1, dur_set2, dur_set3,
        round_bracket, round_code, round_name, round_phase
      )
      VALUES (
        %(no_match)s, %(no_tournament)s, %(no_in_tournament)s, %(local_date)s, %(local_time)s,
        %(team_a_name)s, %(no_team_a)s, %(no_player_a1)s, %(no_player_a2)s,
        %(team_b_name)s, %(no_team_b)s, %(no_player_b1)s, %(no_player_b2)s,
        %(court)s, %(match_points_a)s, %(match_points_b)s,
        %(pts_a_set1)s, %(pts_b_set1)s, %(pts_a_set2)s, %(pts_b_set2)s, %(pts_a_set3)s, %(pts_b_set3)s,
        %(dur_set1)s, %(dur_set2)s, %(dur_set3)s,
        %(round_bracket)s, %(round_code)s, %(round_name)s, %(round_phase)s
      )
      ON CONFLICT (no_match) DO UPDATE SET
        no_tournament = EXCLUDED.no_tournament,
        no_in_tournament = EXCLUDED.no_in_tournament,
        local_date = EXCLUDED.local_date,
        local_time = EXCLUDED.local_time,
        team_a_name = EXCLUDED.team_a_name,
        no_team_a = EXCLUDED.no_team_a,
        no_player_a1 = EXCLUDED.no_player_a1,
        no_player_a2 = EXCLUDED.no_player_a2,
        team_b_name = EXCLUDED.team_b_name,
        no_team_b = EXCLUDED.no_team_b,
        no_player_b1 = EXCLUDED.no_player_b1,
        no_player_b2 = EXCLUDED.no_player_b2,
        court = EXCLUDED.court,
        match_points_a = EXCLUDED.match_points_a,
        match_points_b = EXCLUDED.match_points_b,
        pts_a_set1 = EXCLUDED.pts_a_set1,
        pts_b_set1 = EXCLUDED.pts_b_set1,
        pts_a_set2 = EXCLUDED.pts_a_set2,
        pts_b_set2 = EXCLUDED.pts_b_set2,
        pts_a_set3 = EXCLUDED.pts_a_set3,
        pts_b_set3 = EXCLUDED.pts_b_set3,
        dur_set1 = EXCLUDED.dur_set1,
        dur_set2 = EXCLUDED.dur_set2,
        dur_set3 = EXCLUDED.dur_set3,
        round_bracket = EXCLUDED.round_bracket,
        round_code = EXCLUDED.round_code,
        round_name = EXCLUDED.round_name,
        round_phase = EXCLUDED.round_phase,
        fetched_at = now()
    """

    with conn:
        with conn.cursor() as cur:
            cur.execute(delete_sql, (no_tournament,))
            if match_rows:
                psycopg2.extras.execute_batch(cur, insert_sql, match_rows, page_size=2000)


def main():
    ap = argparse.ArgumentParser(description="ETL: Download Beach matches and store into Postgres (beach_match).")
    ap.add_argument("--years", required=False, help="Example: 2025 or 2022,2023,2024 or 2022-2025")
    ap.add_argument("--country", default=None, help="If set (e.g. CZE), only tournaments with that country in ranking are fetched (recommended).")
    ap.add_argument("--tournament-id", type=int, default=None, help="If set, fetch matches only for this NoTournament (overrides --years/--country selection).")
    ap.add_argument("--throttle", type=float, default=None, help="Override VIS_THROTTLE_SECONDS")
    ap.add_argument("--progress-every", type=int, default=10, help="Print progress every N tournaments")
    args = ap.parse_args()

    # if no tournament-id, years is required
    if not args.tournament_id and not args.years:
        ap.error("--years is required unless --tournament-id is provided")

    # parse years only if they exists
    years = parse_years_arg(args.years) if args.years else []
    if args.throttle is not None:
        os.environ["VIS_THROTTLE_SECONDS"] = str(args.throttle)
    
    client = VisClient()

    conn = get_db_conn()
    try:
        if args.tournament_id:
            # Single tournament test mode
            no_t = args.tournament_id
            log(f"Fetching matches for single tournament: {no_t}")
            req = build_request_matches(no_t)
            xml = client.get_xml(req)
            rows = parse_matches(xml, no_t, client)
            log(f"Fetched match rows: {len(rows)}")
            replace_matches_for_tournament(conn, no_t, rows)
            log(f"Stored match rows for tournament {no_t}: {len(rows)}")
            log("Done.")
            return

        for season in years:
            if args.country:
                t_ids = fetch_tournaments_for_season_by_country_in_ranking(conn, season, args.country)
                log(f"[{season}] tournaments with {args.country} in ranking: {len(t_ids)}")
            else:
                t_ids = fetch_tournaments_for_season(conn, season)
                log(f"[{season}] WARNING: no --country provided -> fetching matches for ALL tournaments: {len(t_ids)}")

            if not t_ids:
                log(f"[{season}] no tournaments to fetch")
                continue

            all_rows: List[Dict[str, Any]] = []
            total = len(t_ids)
            empty = 0

            for i, no_t in enumerate(t_ids, start=1):
                req = build_request_matches(no_t)
                xml = client.get_xml(req)
                rows = parse_matches(xml, no_t, client)
                if rows:
                    all_rows.extend(rows)
                else:
                    empty += 1

                if i % args.progress_every == 0 or i == total:
                    log(f"[{season}] fetched matches {i}/{total} (rows={len(all_rows)}, empty={empty})")

            replace_matches_for_season(conn, season, all_rows)
            log(f"[{season}] stored match rows: {len(all_rows)} (empty tournaments: {empty})")

        log("Done.")
    finally:
        conn.close()

if __name__ == "__main__":
    main()

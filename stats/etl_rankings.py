# stats/etl_rankings.py
from __future__ import annotations

import os
import re
import argparse
from typing import List, Dict, Any, Optional, Tuple
from datetime import datetime
from pathlib import Path
from dotenv import load_dotenv

import psycopg2
import psycopg2.extras

from vis_client import VisClient
load_dotenv(Path(__file__).resolve().parent.parent / ".env")

# --- helpers ---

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

def to_num(v: Optional[str]) -> Optional[float]:
    if v is None or v == "":
        return None
    try:
        return float(v)
    except ValueError:
        return None

def get_db_conn():
    dsn = os.environ["DATABASE_URL_STATS"]
    return psycopg2.connect(dsn, cursor_factory=psycopg2.extras.DictCursor)

def fetch_tournaments_for_season(conn, season: int) -> List[int]:
    with conn.cursor() as cur:
        cur.execute("SELECT no_tournament FROM tournament WHERE season = %s ORDER BY no_tournament", (season,))
        return [int(r["no_tournament"]) for r in cur.fetchall()]

def build_request_ranking(no_tournament: int) -> str:
    return f"""
<Requests>
  <Request Type='GetBeachTournamentRanking' No='{no_tournament}'
           Fields='Position Rank TeamName TeamFederationCode NoTeam EarnedPointsTeam EarningsTotalTeam'/>
</Requests>
""".strip()

def parse_ranking(xml_text: str, no_tournament: int, client: VisClient) -> List[Dict[str, Any]]:
    els = client.parse_elements_by_suffix(xml_text, "BeachTournamentRankingEntry")
    out: List[Dict[str, Any]] = []
    for el in els:
        no_team = to_int(client.attr(el, "NoTeam"))
        if not no_team:
            continue
        out.append({
            "no_tournament": no_tournament,
            "no_team": no_team,
            "position": to_int(client.attr(el, "Position")),
            "rank": to_int(client.attr(el, "Rank")),
            "team_name": client.attr(el, "TeamName"),
            "team_fed_code": client.attr(el, "TeamFederationCode"),
            "earned_points_team": to_num(client.attr(el, "EarnedPointsTeam")),
            "earnings_total_team": to_num(client.attr(el, "EarningsTotalTeam")),
        })
    return out

def replace_rankings_for_season(conn, season: int, ranking_rows: List[Dict[str, Any]]):
    delete_sql = """
      DELETE FROM tournament_ranking
      WHERE no_tournament IN (SELECT no_tournament FROM tournament WHERE season = %s)
    """

    insert_sql = """
      INSERT INTO tournament_ranking
        (no_tournament, no_team, position, rank, team_name, team_fed_code, earned_points_team, earnings_total_team)
      VALUES
        (%(no_tournament)s, %(no_team)s, %(position)s, %(rank)s, %(team_name)s, %(team_fed_code)s,
         %(earned_points_team)s, %(earnings_total_team)s)
      ON CONFLICT (no_tournament, no_team) DO UPDATE SET
        position = EXCLUDED.position,
        rank = EXCLUDED.rank,
        team_name = EXCLUDED.team_name,
        team_fed_code = EXCLUDED.team_fed_code,
        earned_points_team = EXCLUDED.earned_points_team,
        earnings_total_team = EXCLUDED.earnings_total_team,
        fetched_at = now()
    """

    # One transaction: either all or nothing
    with conn:
        with conn.cursor() as cur:
            cur.execute(delete_sql, (season,))
            if ranking_rows:
                psycopg2.extras.execute_batch(cur, insert_sql, ranking_rows, page_size=2000)

# --- main ---

def main():
    ap = argparse.ArgumentParser(description="ETL: Download Beach tournament rankings and store into Postgres (tournament_ranking).")
    ap.add_argument("--years", required=True, help="Example: 2025 or 2022,2023,2024 or 2022-2025")
    ap.add_argument("--throttle", type=float, default=None, help="Override VIS_THROTTLE_SECONDS")
    ap.add_argument("--progress-every", type=int, default=25, help="Print progress every N tournaments")
    args = ap.parse_args()

    years = parse_years_arg(args.years)

    if args.throttle is not None:
        os.environ["VIS_THROTTLE_SECONDS"] = str(args.throttle)

    client = VisClient()

    conn = get_db_conn()
    try:
        for season in years:
            tournament_ids = fetch_tournaments_for_season(conn, season)
            if not tournament_ids:
                print(f"[{season}] no tournaments found in DB -> run etl_tournaments.py first")
                continue

            all_rows: List[Dict[str, Any]] = []
            total = len(tournament_ids)
            empty = 0

            for i, no_t in enumerate(tournament_ids, start=1):
                req = build_request_ranking(no_t)
                xml = client.get_xml(req)
                rows = parse_ranking(xml, no_t, client)
                if rows:
                    all_rows.extend(rows)
                else:
                    empty += 1

                if i % args.progress_every == 0 or i == total:
                    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                    print(f"[{ts}] [{season}] fetched rankings {i}/{total} (rows={len(all_rows)}, empty={empty})")

            # REPLACE per season (transactionally)
            replace_rankings_for_season(conn, season, all_rows)
            print(f"[{season}] stored ranking rows: {len(all_rows)} (empty tournaments: {empty})")
    finally:
        conn.close()
    print("Done.")

if __name__ == "__main__":
    main()
# stats/etl_tournaments.py
from __future__ import annotations

import os
import re
import argparse
import datetime as dt
from typing import List, Dict, Any, Optional
from pathlib import Path
from dotenv import load_dotenv

import psycopg2
import psycopg2.extras

from vis_client import VisClient
load_dotenv(Path(__file__).resolve().parent.parent / ".env")

DEFAULT_TYPES_FILTER = (
    "ProTourElite16 ProTourChallenge ProTourFinals ProTourFutures "
    "WorldChamp ContinentalChamp ContinentalChampU18 ContinentalChampU19 "
    "ContinentalChampU20 ContinentalChampU21 ContinentalChampU22 "
    "JuniorWorldChamp OlympicGames WorldChampU19 WorldChampU21 YouthWorldChamp "
    "YouthOlympicGames ZonalTour"
)
# Note: VIS type 14 "YouthWorldChamp" is the U18 World Championships (e.g. MU182025, MU192026).

# --- helpers ---

def parse_years_arg(years: str) -> List[int]:
    """
    Supports formats:
      --years 2025
      --years 2022,2023,2024
      --years 2022-2025
    """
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
    if v is None:
        return None
    try:
        return int(v)
    except ValueError:
        return None

def to_date(v: Optional[str]) -> Optional[dt.date]:
    if not v:
        return None
    try:
        return dt.date.fromisoformat(v)
    except ValueError:
        return None

def get_db_conn():
    dsn = os.environ["DATABASE_URL_STATS"]
    return psycopg2.connect(dsn, cursor_factory=psycopg2.extras.DictCursor)

def upsert_tournaments(conn, rows: List[Dict[str, Any]]):
    """
    UPSERT into the tournament table.
    """
    sql = """
    INSERT INTO tournament
      (no_tournament, no_event, code, status, name, title,
       start_date, start_date_qual, start_date_main_draw,
       gender, type, season, organizer_type, organizer_code)
    VALUES
      (%(no_tournament)s, %(no_event)s, %(code)s, %(status)s, %(name)s, %(title)s,
       %(start_date)s, %(start_date_qual)s, %(start_date_main_draw)s,
       %(gender)s, %(type)s, %(season)s, %(organizer_type)s, %(organizer_code)s)
    ON CONFLICT (no_tournament) DO UPDATE SET
      code = EXCLUDED.code,
      no_event = EXCLUDED.no_event,
      status = EXCLUDED.status,
      name = EXCLUDED.name,
      title = EXCLUDED.title,
      start_date = EXCLUDED.start_date,
      start_date_qual = EXCLUDED.start_date_qual,
      start_date_main_draw = EXCLUDED.start_date_main_draw,
      gender = EXCLUDED.gender,
      type = EXCLUDED.type,
      season = EXCLUDED.season,
      organizer_type = EXCLUDED.organizer_type, 
      organizer_code = EXCLUDED.organizer_code,
      fetched_at = now();
    """
    with conn.cursor() as cur:
        psycopg2.extras.execute_batch(cur, sql, rows, page_size=500)

def build_request_tournament_list(season: int, types_filter: Optional[str]) -> str:
    # Note: VIS filter "Types" may be ignored sometimes, but it's okay.
    # If you don't want filtering, pass types_filter=None.
    filter_part = f"<Filter Season='{season}' Types='{types_filter}'/>" if types_filter else f"<Filter Season='{season}'/>"
    return f"""
<Requests>
  <Request Type='GetBeachTournamentList' Fields='No NoEvent Code Status Name Title StartDateQualification StartDateMainDraw Gender Type OrganizerType OrganizerCode'>
    {filter_part}
  </Request>
</Requests>
""".strip()

def parse_tournaments(xml_text: str, season: int, client: VisClient) -> List[Dict[str, Any]]:
    els = client.parse_elements_by_suffix(xml_text, "BeachTournament")
    out: List[Dict[str, Any]] = []    
    for el in els:
        no_t = to_int(client.attr(el, "No"))
        if not no_t:
            continue
        qual = to_date(client.attr(el, "StartDateQualification"))
        main = to_date(client.attr(el, "StartDateMainDraw"))
        start = qual or main  # fallback – if not qualification then main draw
        out.append({
            "no_tournament": no_t,
            "no_event": to_int(client.attr(el, "NoEvent")),
            "code": client.attr(el, "Code"),
            "status": to_int(client.attr(el, "Status")),
            "name": client.attr(el, "Name"),
            "title": client.attr(el, "Title"),
            "start_date": start,
            "start_date_qual": qual,
            "start_date_main_draw": main,
            "gender": client.attr(el, "Gender"),
            "type": client.attr(el, "Type"),
            "season": season,
            "organizer_type": to_int(client.attr(el, "OrganizerType")),
            "organizer_code": client.attr(el, "OrganizerCode"),
        })
    return out

# --- main ---

def main():
    ap = argparse.ArgumentParser(description="ETL: Download Beach tournaments and store into Postgres (tournament table).")
    ap.add_argument("--years", required=True, help="Example: 2025 or 2022,2023,2024 or 2022-2025")
    ap.add_argument("--types", default=DEFAULT_TYPES_FILTER,
                    help="VIS Types filter (space-separated). Use empty string to disable.")
    ap.add_argument("--throttle", type=float, default=None, help="Override VIS_THROTTLE_SECONDS")
    args = ap.parse_args()

    years = parse_years_arg(args.years)
    types_filter = args.types.strip() if args.types is not None else DEFAULT_TYPES_FILTER
    if types_filter == "":
        types_filter = None

    # override throttle if provided
    if args.throttle is not None:
        os.environ["VIS_THROTTLE_SECONDS"] = str(args.throttle)

    client = VisClient()

    total = 0
    with get_db_conn() as conn:
        for y in years:
            req = build_request_tournament_list(y, types_filter)
            xml = client.get_xml(req)
            rows = parse_tournaments(xml, y, client)

            if not rows:
                print(f"[{y}] WARNING: no tournaments parsed (maybe filter too strict?)")
                continue

            upsert_tournaments(conn, rows)
            total += len(rows)
            print(f"[{y}] stored tournaments: {len(rows)}")

    print(f"Done. Total tournaments stored/updated: {total}")

if __name__ == "__main__":
    main()

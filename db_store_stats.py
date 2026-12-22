# db_store_stats.py
import os
import psycopg2
import psycopg2.extras

def db():
    # separate env, not messing with the fivb_monitor
    url = os.getenv("DATABASE_URL_STATS", "postgresql://postgres:postgres@localhost:5432/fivb_stats")
    return psycopg2.connect(url, cursor_factory=psycopg2.extras.DictCursor)

def replace_season(conn, season: int, tournaments, rankings, matches):
    """
    Safe 'replace per season' in one transaction.
    tournaments: list[dict]
    rankings: list[dict] with no_tournament
    matches: list[dict] with no_tournament
    """
    with conn:
        with conn.cursor() as cur:
            # 1) delete matches and ranking for tournaments of the season
            cur.execute("""
                DELETE FROM beach_match
                WHERE no_tournament IN (SELECT no_tournament FROM tournament WHERE season = %s)
            """, (season,))
            cur.execute("""
                DELETE FROM tournament_ranking
                WHERE no_tournament IN (SELECT no_tournament FROM tournament WHERE season = %s)
            """, (season,))
            cur.execute("DELETE FROM tournament WHERE season = %s", (season,))

            # 2) insert tournaments
            psycopg2.extras.execute_batch(cur, """
                INSERT INTO tournament(no_tournament, code, status, name, title, start_date, gender, type, season)
                VALUES (%(no_tournament)s,%(code)s,%(status)s,%(name)s,%(title)s,%(start_date)s,%(gender)s,%(type)s,%(season)s)
            """, tournaments, page_size=500)

            # 3) insert ranking
            if rankings:
                psycopg2.extras.execute_batch(cur, """
                    INSERT INTO tournament_ranking(no_tournament, no_team, position, rank, team_name, team_fed_code,
                                                  earned_points_team, earnings_total_team)
                    VALUES (%(no_tournament)s,%(no_team)s,%(position)s,%(rank)s,%(team_name)s,%(team_fed_code)s,
                            %(earned_points_team)s,%(earnings_total_team)s)
                """, rankings, page_size=2000)

            # 4) insert matches
            if matches:
                psycopg2.extras.execute_batch(cur, """
                    INSERT INTO beach_match(no_match, no_tournament, no_in_tournament, local_date, local_time,
                                           team_a_name, no_team_a, no_player_a1, no_player_a2,
                                           team_b_name, no_team_b, no_player_b1, no_player_b2,
                                           court, match_points_a, match_points_b,
                                           pts_a_set1, pts_b_set1, pts_a_set2, pts_b_set2, pts_a_set3, pts_b_set3,
                                           dur_set1, dur_set2, dur_set3,
                                           round_bracket, round_code, round_name, round_phase)
                    VALUES (%(no_match)s,%(no_tournament)s,%(no_in_tournament)s,%(local_date)s,%(local_time)s,
                            %(team_a_name)s,%(no_team_a)s,%(no_player_a1)s,%(no_player_a2)s,
                            %(team_b_name)s,%(no_team_b)s,%(no_player_b1)s,%(no_player_b2)s,
                            %(court)s,%(match_points_a)s,%(match_points_b)s,
                            %(pts_a_set1)s,%(pts_b_set1)s,%(pts_a_set2)s,%(pts_b_set2)s,%(pts_a_set3)s,%(pts_b_set3)s,
                            %(dur_set1)s,%(dur_set2)s,%(dur_set3)s,
                            %(round_bracket)s,%(round_code)s,%(round_name)s,%(round_phase)s)
                """, matches, page_size=2000)

from __future__ import annotations
import dataclasses
from dataclasses import dataclass
from datetime import datetime, date, timedelta
from typing import List, Optional, Dict, Tuple
from datetime import date
from db_store import Storage
import time
import logging
import os
import xml.etree.ElementTree as ET
import urllib.parse
import requests
import html

# WITHDRAWN_STATES = ["Withdrawn", "WithdrawnWithMedicalCert", "Deleted", "Unknown"]
# STATUSES_TO_FETCH = ["Registered"] + WITHDRAWN_STATES

try:
    # Python 3.9+
    from zoneinfo import ZoneInfo
except ImportError:
    ZoneInfo = None  # Fallback, not critical for server envs using 3.11+

FIVB_XML_ENDPOINT = "https://www.fivb.org/vis2009/XmlRequest.asmx"
DEFAULT_TZ = "Europe/Prague"

# ---------- Logging ----------
logger = logging.getLogger("fivb")
handler = logging.StreamHandler()
handler.setFormatter(logging.Formatter("[%(levelname)s] %(message)s"))
logger.addHandler(handler)
logger.setLevel(logging.INFO)

# ---------- Data models ----------
@dataclass(frozen=True)
class Event:
    no: int
    code: str
    name: str
    start_date: date
    end_date: date

@dataclass(frozen=True)
class BeachTournamentRef:
    tournament_no: int
    gender: Optional[str]  # 'M'/'W' or None if not provided

@dataclass(frozen=True)
class BeachTeam:
    fivb_team_no: Optional[int]
    no_player1: Optional[int]
    no_player2: Optional[int]
    name: str
    rank: Optional[int]
    status: str  # 'Registered' / 'Withdrawn' / 'WithdrawnWithMedicalCert' / 'Unknown'
    country_code: Optional[str] = None

@dataclass
class EventTeamsSnapshot:
    event: Event
    tournaments: List[BeachTournamentRef]
    teams_by_tournament: Dict[int, List[BeachTeam]]  # tournament_no -> teams


# ---------- Helpers ----------
def _today(tz: str = DEFAULT_TZ) -> date:
    if ZoneInfo is not None:
        return datetime.now(ZoneInfo(tz)).date()
    return datetime.now().date()

def _encode_request(xml_body: str) -> str:
    return urllib.parse.urlencode({"Request": xml_body})

def _build_url(xml_body: str) -> str:
    return f"{FIVB_XML_ENDPOINT}?{_encode_request(xml_body)}"

def _parse_date_yyyy_mm_dd(value: str) -> date:
    # VIS returns just 'YYYY-MM-DD' (without time)
    return datetime.strptime(value[:10], "%Y-%m-%d").date()

def _xml_text(node: Optional[ET.Element], attr: str, default: Optional[str] = None) -> Optional[str]:
    if node is None:
        return default
    return node.attrib.get(attr, default)


# ---------- Network with retries (15 minutes between retries) ----------
class HttpClient:
    def __init__(self, session: Optional[requests.Session] = None,
                 application_id: Optional[str] = "FIVB.12ndr.WithdrawnMonitor",
                 per_attempt_timeout: int = 30,
                 retry_wait_seconds: int = 15 * 60,  # 15 minutes
                 max_attempts: int = 3):
        self.session = session or requests.Session()
        self.per_attempt_timeout = per_attempt_timeout
        self.retry_wait_seconds = retry_wait_seconds
        self.max_attempts = max_attempts
        self.headers = {
            "User-Agent": f"FIVB-Fetcher/1.0 (+python; contact=dev)",
        }
        # it's recommended to use "Application" header
        if application_id:
            self.headers["Application"] = application_id  # configured

    def get_xml(self, url: str) -> ET.Element:
        last_exc: Optional[Exception] = None
        for attempt in range(1, self.max_attempts + 1):
            try:
                resp = self.session.get(url, headers=self.headers, timeout=self.per_attempt_timeout)
                if resp.status_code != 200 or not resp.text.strip():
                    raise requests.RequestException(f"Bad status {resp.status_code} or empty body")
                try:
                    root = ET.fromstring(resp.text)
                except ET.ParseError as pe:
                    raise requests.RequestException(f"XML parse error: {pe}") from pe

                return root
            except Exception as exc:
                last_exc = exc
                logger.warning(f"Attempt {attempt}/{self.max_attempts} failed for {url}: {exc}")
                if attempt < self.max_attempts:
                    logger.info(f"Waiting {self.retry_wait_seconds} seconds before retry...")
                    time.sleep(self.retry_wait_seconds)
        assert last_exc is not None
        raise last_exc


# ---------- FIVB queries ----------
def q_get_event_list(start: date, end: date) -> str:
    xml = (
        "<Requests>"
        "<Request Type='GetEventList' Fields='Code Name StartDate EndDate'>"
        f"<Filter IsVisManaged='True' NoParentEvent='0' HasBeachTournament='True' "
        f"StartDate='{start.isoformat()}' EndDate='{end.isoformat()}' />"
        "</Request>"
        "</Requests>"
    )
    return _build_url(xml)

def q_get_beach_tournament_list_by_event(no_event: int) -> str:
    xml = (
        "<Requests>"
        "<Request Type='GetBeachTournamentList' "
        "Fields='No NoEvent Code Name Title Gender Type Status StartDateQualification StartDateMainDraw'>"
        f"<Filter NoEvent='{no_event}'/>"
        "</Request>"
        "</Requests>"
    )
    return _build_url(xml)

def q_get_event(no: int) -> str:
    xml = (
        "<Requests>"
        f"<Request Type='GetEvent' No='{no}'/>"
        "</Requests>"
    )
    return _build_url(xml)

def q_get_beach_team_list(no_tournament: int) -> str:
    xml = (
        "<Requests>"
        "<Request Type='GetBeachTeamList' "
        "Fields='No NoPlayer1 NoPlayer2 Name Rank Player1FederationCode Status'>"
        f"<Filter NoTournament='{no_tournament}'/>"
        "</Request>"
        "</Requests>"
    )
    return _build_url(xml)


# ---------- Parsers ----------
def parse_event_list(root: ET.Element) -> List[Event]:
    events: List[Event] = []
    # The structure is <Response> <Event ... />
    for ev in root.findall(".//Event"):
        try:
            no = int(ev.attrib.get("No", "0"))
        except ValueError:
            continue
        code = ev.attrib.get("Code", "")
        name = ev.attrib.get("Name", "")
        s = _xml_text(ev, "StartDate", "")
        e = _xml_text(ev, "EndDate", "")
        if not s or not e:
            continue
        start_date = _parse_date_yyyy_mm_dd(s)
        end_date = _parse_date_yyyy_mm_dd(e)
        events.append(Event(no=no, code=code, name=name, start_date=start_date, end_date=end_date))
    return events

def parse_event_tournaments(root: ET.Element) -> List[BeachTournamentRef]:
    refs: List[BeachTournamentRef] = []

    def _collect_from_event_node(event_node: ET.Element):
        for bt in event_node.findall(".//BeachTournament"):
            # No
            try:
                tno = int(bt.attrib.get("No", "0"))
            except ValueError:
                continue

            # Gender can be 'M'/'W' or '0'/'1'
            gender_raw = bt.attrib.get("Gender")            
            gender_map = {"0": "M", "1": "W"}
            gender = gender_map.get(gender_raw, gender_raw)
            refs.append(BeachTournamentRef(tournament_no=tno, gender=gender))

    # 1) Usually the 'BeachTournament' is inside the <Event> node
    for ev in root.findall(".//Event"):
        _collect_from_event_node(ev)
    if refs:
        return refs

    # 2) Content like standalone XML (CDATA)
    content_nodes = root.findall(".//Content")
    for c in content_nodes:
        content_text = (c.text or "").strip()
        if not content_text:
            continue
        content_text = html.unescape(content_text)
        content_text = content_text.lstrip("\ufeff").strip()
        if not content_text:
            continue
        try:
            inner_root = ET.fromstring(content_text)
            _collect_from_event_node(inner_root)
        except ET.ParseError:
            continue
    if refs:
        return refs

    # 3) Sometimes some responses puts XML inside the Content attribute
    for node in root.iter():
        content_attr = node.attrib.get("Content")
        if not content_attr:
            continue
        content_text = html.unescape(content_attr).lstrip("\ufeff").strip()
        if not content_text:
            continue
        try:
            inner_root = ET.fromstring(content_text)
            _collect_from_event_node(inner_root)
        except ET.ParseError:
            continue

    return refs

def parse_beach_tournament_list(root: ET.Element) -> List[BeachTournamentRef]:
    refs: List[BeachTournamentRef] = []
    gender_map = {"0": "M", "1": "W"}

    for bt in root.findall(".//BeachTournament"):
        tno = _to_int(bt.attrib.get("No"))
        if not tno:
            continue

        gender_raw = bt.attrib.get("Gender")
        gender = gender_map.get(gender_raw, gender_raw)

        refs.append(BeachTournamentRef(tournament_no=tno, gender=gender))

    return refs

STATUS_CODE_TO_NAME = {
    "0": "Registered",
    "1": "Deleted",
    "2": "Withdrawn",
    "3": "WithdrawnWithMedicalCert",
    "4": "Unknown",
}

def map_status_from_xml(node: ET.Element) -> str:
    raw = node.attrib.get("Status")
    if raw is None:
        # fallback – if no status, let's use 'Registered'
        return "Registered"
    # works for both string or number
    if raw in STATUS_CODE_TO_NAME:
        return STATUS_CODE_TO_NAME[raw]
    # if we gets string directly
    if raw in ["Registered", "Deleted", "Withdrawn", "WithdrawnWithMedicalCert", "Unknown"]:
        return raw
    # let's log anything else → Unknown
    logger.warning(f"Unrecognized team status from VIS: {raw!r}, mapping to 'Unknown'")
    return "Unknown"

def _to_int(s: Optional[str]) -> Optional[int]:
    if s is None:
        return None
    s = s.strip()
    return int(s) if s.isdigit() else None

def parse_teams(root: ET.Element) -> List[BeachTeam]:
    teams: List[BeachTeam] = []
    for node in root.findall(".//BeachTeam"):
        team_no = _to_int(node.attrib.get("No"))
        no1 = _to_int(node.attrib.get("NoPlayer1"))
        no2 = _to_int(node.attrib.get("NoPlayer2"))

        name = node.attrib.get("Name", "")
        rank = node.attrib.get("Rank")
        rank_i = int(rank) if rank and rank.isdigit() else None
        
        cc = node.attrib.get("Player1FederationCode")
        if not cc:
            cc = node.attrib.get("CountryCode") or node.attrib.get("NF")
        if cc:
            cc = cc.strip().upper()
            if len(cc) != 3:
                cc = None

        status = map_status_from_xml(node)

        teams.append(
            BeachTeam(
                fivb_team_no=team_no,
                no_player1=no1,
                no_player2=no2,
                name=name,
                rank=rank_i,
                status=status,
                country_code=cc,
            )
        )
    return teams

def dedupe_teams(team_list: List["BeachTeam"]) -> List["BeachTeam"]:
    by_key: Dict[tuple, BeachTeam] = {}

    priority = {
        "Unknown": 4,
        "Deleted": 3,
        "WithdrawnWithMedicalCert": 2,
        "Withdrawn": 1,
        "Registered": 0,
    }

    for t in team_list:
        n1 = t.no_player1
        n2 = t.no_player2

        is_placeholder = (n1 in (None, 0)) and (n2 in (None, 0))

        if is_placeholder:
            # distinguish multiple ???/??? using VIS team id when available
            if t.fivb_team_no is not None:
                key = ("placeholder", t.fivb_team_no)
            else:
                key = ("placeholder", id(t))
        else:
            key = ("players", n1, n2)

        existing = by_key.get(key)
        if existing is None or priority.get(t.status, 0) > priority.get(existing.status, 0):
            by_key[key] = t

    return list(by_key.values())


def notify_error(msg: str):
    webhook = os.getenv("DISCORD_WEBHOOK_URL") or os.getenv("SLACK_WEBHOOK_URL")
    if webhook:
        try:
            requests.post(webhook, json={"content": msg}, timeout=10)
        except Exception:
            pass  # no need to fail just due to a notification

    # Email – optional
    if os.getenv("ALERT_EMAIL_TO"):
        import smtplib
        from email.mime.text import MIMEText
        mail_to = os.getenv("ALERT_EMAIL_TO")
        body = MIMEText(msg)
        body['Subject'] = "FIVB Scraper Error"
        body['From'] = os.getenv("SMTP_FROM", "scraper@localhost")
        body['To'] = mail_to
        try:
            smtp = smtplib.SMTP(os.getenv("SMTP_HOST", "localhost"), int(os.getenv("SMTP_PORT", "25")))
            smtp.sendmail(body['From'], [mail_to], body.as_string())
            smtp.quit()
        except Exception:
            pass

# ---------- Core orchestration ----------
class FIVBService:
    def __init__(self, client: HttpClient, max_requests_per_run: int = 20):
        self.client = client
        self.max_requests_per_run = max_requests_per_run
        self._request_count = 0

    def _track(self, n: int = 1):
        self._request_count += n
        if self._request_count > self.max_requests_per_run:
            raise RuntimeError(
                f"The limit of request is over ({self._request_count} > {self.max_requests_per_run}). "
                f"Make the list of events smaller or increase the requests limit."
            )

    def fetch_upcoming_events(self, year: int, window_days: int = 28, tz: str = DEFAULT_TZ) -> List[Event]:
        start = date(year, 1, 1)
        end = date(year, 12, 31)
        url = q_get_event_list(start, end)
        self._track()
        root = self.client.get_xml(url)
        all_events = parse_event_list(root)

        today = _today(tz)
        future_window_end = today + timedelta(days=window_days)

        # just events with start_date in future up to 28 days (included)
        selected = [
            ev for ev in all_events
            if ev.start_date >= today and ev.start_date <= future_window_end
        ]

        logger.info(f"Found {len(all_events)} events, selected {len(selected)} in the {window_days} days window.")
        return selected

    def fetch_event_tournaments(self, event_no: int) -> List[BeachTournamentRef]:
        url = q_get_event(event_no)
        self._track()
        root = self.client.get_xml(url)
        print("RAW XML:", ET.tostring(root)[:500])
        refs = parse_event_tournaments(root)

        if refs:
            return refs

        logger.info(f"(event {event_no}) GetEvent returned no BeachTournament, trying GetBeachTournamentList fallback")
        url = q_get_beach_tournament_list_by_event(event_no)
        self._track()
        root = self.client.get_xml(url)
        print("FALLBACK RAW XML:", ET.tostring(root)[:2000])
        return parse_beach_tournament_list(root)

    def fetch_teams_for_tournament(self, tournament_no: int) -> List[BeachTeam]:
        """Fetch all teams for the tournament and dedupe by status priority."""
        url = q_get_beach_team_list(tournament_no)
        self._track()
        try:
            root = self.client.get_xml(url)
        except IndexError:
            return []

        teams = parse_teams(root)
        print("RAW teams:", len(teams), "sample keys:", [(t.fivb_team_no, t.no_player1, t.no_player2) for t in teams[:5]])
        return dedupe_teams(teams)

    def run(self, year: int) -> List[EventTeamsSnapshot]:
        snapshots: List[EventTeamsSnapshot] = []
        events = self.fetch_upcoming_events(year=year)

        for ev in events:
            try:
                tournaments = self.fetch_event_tournaments(ev.no)
            except Exception as e:
                logger.warning(f"(event {ev.no}) GetEvent failed: {e} — skipping this event")
                continue

            teams_by_tournament: Dict[int, List[BeachTeam]] = {}
            for tref in tournaments:
                teams_by_tournament[tref.tournament_no] = self.fetch_teams_for_tournament(tref.tournament_no)

            snapshots.append(EventTeamsSnapshot(
                event=ev,
                tournaments=tournaments,
                teams_by_tournament=teams_by_tournament
            ))

        return snapshots


# ---------- CLI example ----------
def main():    
    import argparse
    try:
        parser = argparse.ArgumentParser(description="Fetch FIVB beach tournaments upcoming window")
        parser.add_argument("--year", type=int, default=date.today().year)
        parser.add_argument("--window-days", type=int, default=28)
        parser.add_argument("--max-requests", type=int, default=61)
        parser.add_argument("--timeout", type=int, default=30)
        parser.add_argument("--retry-wait", type=int, default=15*60, help="Seconds between retries (default 900)")
        parser.add_argument("--max-attempts", type=int, default=3)
        parser.add_argument("--application-id", type=str, default="FIVB.12ndr.WithdrawnMonitor",  help="Application identification (Application header in requests)")
        parser.add_argument("--tz", type=str, default=DEFAULT_TZ)
        args = parser.parse_args()

        client = HttpClient(
            application_id=args.application_id,
            per_attempt_timeout=args.timeout,
            retry_wait_seconds=args.retry_wait,
            max_attempts=args.max_attempts
        )
        svc = FIVBService(client, max_requests_per_run=args.max_requests)

        #snapshots = svc.run(args.year)
        test_events = [1778, 1779]

        # Output to console and file
        output_lines = []

        for ev in test_events:
            print(f"\n=== EVENT {ev} ===")

            tournaments = svc.fetch_event_tournaments(ev)
            print("TOURNAMENTS:", tournaments)

            for tref in tournaments:
                teams = svc.fetch_teams_for_tournament(t.tournament_no)
                print(f"  Tournament {t.tournament_no}: {len(teams)} teams")
                sub_header = f"  Tournament {tref.tournament_no} ({tref.gender or '?'}) — teams: {len(teams)}"
                print(sub_header)
                output_lines.append(sub_header)

                for t in teams:
                    line = f"    [{t.status}] No={t.fivb_team_no} {t.name} (rank={t.rank}, players={t.no_player1}/{t.no_player2})"
                    print(line)
                    output_lines.append(line)

        # store = Storage()  # takes DATABASE_URL/PG* variables, otherwise local defaults
        # store.persist_snapshots(snapshots, run_date=date.today())
        print("✅ Saved in the DB.")
    except Exception as e:
        msg = f"❌ Scraper crashed: {e}"
        print(msg)
        notify_error(msg)
        raise

if __name__ == "__main__":
    main()

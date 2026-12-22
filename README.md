# FIVB Monitor & Beach Volleyball Statistics

This repository contains two related tools hosted at **https://fivb.cz**:

1. **Withdrawn Teams Monitor** — automatically checks upcoming FIVB beach-volleyball tournaments, records team snapshots and withdrawals, and serves a web UI and JSON API.
2. **Statistics Manager** — manually imports historical FIVB VIS tournament, ranking, and match data into a separate PostgreSQL database and produces Excel workbooks through a password-protected administration page.

> **Deployment status (18 October 2026):** The statistics administration page is running at `https://fivb.cz/stats`; the full import and Excel export were successfully tested. This README deliberately does **not** contain any real passwords, private keys, or database connection strings with credentials.

## 1. Hosting and application

| Item | Value |
| --- | --- |
| Provider | Hetzner Cloud, Ubuntu 24.04 LTS |
| Server | `91.99.24.177` (`fivb-monitor`) |
| Public website | `https://fivb.cz` |
| Statistics administration | `https://fivb.cz/stats` (HTTP Basic authentication) |
| Application directory | `/opt/fivb-monitor` |
| Python virtual environment | `/opt/fivb-monitor/.venv` |
| FastAPI entry point | `main:app` |
| systemd unit | `fivb-monitor.service` |
| Uvicorn bind address | `127.0.0.1:8000` |
| Environment file | `/opt/fivb-monitor/.env` |

The service definition is stored at `/etc/systemd/system/fivb-monitor.service`. At the time of deployment, Uvicorn runs as a **single process under `root`** with `WorkingDirectory=/opt/fivb-monitor` and `EnvironmentFile=/opt/fivb-monitor/.env`. This is the *current configuration*, not an ideal long-term security setup.

### SSH login — current procedure

Connect as `root` using the **new ED25519 SSH key** stored on the Windows laptop. Password-based root SSH login is disabled (`PermitRootLogin prohibit-password`, also shown by OpenSSH as `without-password`).

```powershell
ssh -v -o IdentitiesOnly=yes -i "$env:USERPROFILE\.ssh\fivb_hetzner_2026" root@91.99.24.177
```

SFTP / WinSCP: host `91.99.24.177`, port `22`, username `root`, authentication **private key** (`fivb_hetzner_2026`). Keep the private key secure; never upload it to the repository or share it. The SSH key is separate from the PostgreSQL passwords and the `/stats` administrator password.

### Useful server commands

```bash
cd /opt/fivb-monitor
systemctl status fivb-monitor.service --no-pager
journalctl -u fivb-monitor.service -n 100 --no-pager
```

After editing the FastAPI application:

```bash
cd /opt/fivb-monitor
.venv/bin/python -m py_compile main.py stats_admin.py
systemctl restart fivb-monitor.service
systemctl status fivb-monitor.service --no-pager
```

Restarting FastAPI briefly interrupts the website; it does not restart PostgreSQL. Avoid restarting while a `/stats` import is in progress. SSH diagnostics previously used `LogLevel DEBUG3`; ensure the production SSH configuration is returned to `LogLevel INFO` if that diagnostic change remains.

## 2. Environment variables and passwords

The server loads `/opt/fivb-monitor/.env` via systemd. **Never commit or publish `.env`.** It contains credentials for *different accounts with different purposes*:

```dotenv
# Existing withdrawal monitor database
DATABASE_URL=postgresql://fivb_user:<MONITOR_DB_PASSWORD>@localhost:5432/fivb_monitor

# Historical statistics database — separate account and password
DATABASE_URL_STATS=postgresql://fivb_stats_user:<STATS_DB_PASSWORD>@localhost:5432/fivb_stats

# Password-protected statistics administration page
STATS_ADMIN_USER=admin
STATS_ADMIN_PASSWORD=<SEPARATE_STRONG_ADMIN_PASSWORD>

# Optional; these paths are the application defaults
# STATS_DIR=/opt/fivb-monitor/stats
# STATS_EXPORT_DIR=/opt/fivb-monitor/stats/exports
```

The values between angle brackets are **placeholders**, not working passwords. When creating a PostgreSQL URL, percent-encode special characters in its password as necessary. `STATS_ADMIN_PASSWORD` is independent of both database passwords and the root SSH password.

Do not show `.env` contents when sharing logs or troubleshooting. If any credential is exposed, rotate it.

## 3. PostgreSQL databases

Both PostgreSQL databases run locally on the Hetzner server and must be kept separate:

| Database | Database role | Purpose |
| --- | --- | --- |
| `fivb_monitor` | `fivb_user` | Automatic withdrawal monitoring, snapshots, events, players and teams |
| `fivb_stats` | `fivb_stats_user` | Historical tournaments, rankings, matches and tournament classification |

The **statistics database has its own password** set when `fivb_stats_user` was created. That password is stored as part of `DATABASE_URL_STATS` in `.env`; the monitor's `DATABASE_URL` must not be changed when working on statistics.

The `fivb_stats` schema was installed using `schema_stats.sql` and contains:

- Tables: `tournament`, `tournament_ranking`, `beach_match`, `tournament_class_override`.
- View: `v_tournament_class` — groups events into `Core`, `Zonal`, and `Ignore` (with manual classification overrides).

The tables and view belong to `fivb_stats_user`. The schema and Python import logic may evolve; verify that the server's `schema_stats.sql` matches the latest local schema before applying changes.

Read-only checks on the server:

```bash
sudo -u postgres psql -lqt
sudo -u postgres psql -d fivb_stats -c '\dt'
sudo -u postgres psql -d fivb_stats -c '\dv'
```

For manual application-user connectivity testing (does not print credentials):

```bash
cd /opt/fivb-monitor/stats
../.venv/bin/python -c "from etl_tournaments import get_db_conn; c=get_db_conn(); print('PostgreSQL OK'); c.close()"
```

## 4. Withdrawn Teams Monitor (automatic)

### Data collection

`fivb_scraper.py` queries the FIVB VIS XML API (`GetEventList`, `GetEvent`, `GetBeachTeamList`) for upcoming events in a rolling 28-day window, normalizes teams, and stores timestamped snapshots in `fivb_monitor`.

A team's `withdrawn_at` is determined by its first disappearance relative to the previous crawl. The monitor is scheduled by **cron three times daily** and does not require a year argument:

```bash
cd /opt/fivb-monitor
.venv/bin/python fivb_scraper.py
```

This automatic monitor is separate from the manually initiated Statistics Manager. The production cron schedule should be inspected before modifying it:

```bash
crontab -l
```

### Public JSON API

Responses use UTF-8 JSON and ISO date strings where applicable.

**Withdrawals by FIVB tournament number**

```http
GET /api/tournament/{fivb_no}/withdrawals
```

Example: `GET /api/tournament/8136/withdrawals`

Illustrative response (IDs and values are examples):

```json
[
  {
    "team_id": 123,
    "display_name": "Perusic/Schweiner",
    "player1_name": "Ondrej Perusic",
    "player2_name": "David Schweiner",
    "fivb_player1_no": 11111,
    "fivb_player2_no": 22222,
    "country_code": "CZE",
    "withdrawn_at": "2025-11-18",
    "withdrawn_status": "Withdrawn",
    "tournament_id": 10,
    "tournament_fivb_no": 8136,
    "event_id": 5,
    "event_fivb_no": 1559,
    "last_checked": "2025-11-19"
  }
]
```

`withdrawn_at` records first disappearance from the VIS team list; `last_checked` is the most recent crawl date for that tournament (`MAX(crawl_run.run_date)`).

**Withdrawals by TCODE**

```http
GET /api/tcode/{tcode}/withdrawals
```

Examples: `/api/tcode/MITA2025/withdrawals` and `/api/tcode/WITA2025/withdrawals`.

TCODE format: `M` or `W` (gender), followed by a three-letter event code and year, e.g. `MITA2025`. The code is mapped internally to an event code such as `BVB-ITA2025`. Response fields match the tournament-number endpoint. Invalid TCODE values return HTTP `400`; missing events/tournaments return `404`.

The API is defined in `api.py` and included from `main.py` under the `/api` prefix.

## 5. Statistics Manager (`/stats`)

Open **https://fivb.cz/stats** and log in using the **HTTP Basic** credentials configured with `STATS_ADMIN_USER` and `STATS_ADMIN_PASSWORD`.

The web page provides a year input and two actions:

- **Import + Excel** — run three FIVB VIS imports, then export the Excel file.
- **Pouze Excel** — generate a new Excel file from existing `fivb_stats` data, without calling the VIS import scripts.

The page displays current progress and script output, then enables **Stáhnout Excel** when the export has completed successfully. Outputs are stored in `/opt/fivb-monitor/stats/exports/cze_beach_<YEAR>.xlsx`.

### Import stages

The complete workflow is sequential and runs these scripts:

```bash
cd /opt/fivb-monitor/stats
../.venv/bin/python etl_tournaments.py --years 2025
../.venv/bin/python etl_rankings.py --years 2025
../.venv/bin/python etl_matches.py --years 2025 --country CZE
../.venv/bin/python export_excel.py --years 2025 --out exports/cze_beach_2025.xlsx
```

The web page invokes the same scripts using the server's Python virtual environment and the selected year. Matches are imported from tournaments with Czech participation, including non-Czech matches from those tournaments. The exporter produces a workbook for the selected year, including Czech-team match analysis.

**Verified reference run for 2025** (recorded during the October 2026 local import): 235 tournaments, 4,809 ranking rows, and 5,052 matches from 94 tournaments with Czech participation. Numbers can change when FIVB VIS data changes. A complete web-based import and export subsequently finished successfully on Hetzner.

### Administration endpoints

| Route | Method | Purpose |
| --- | --- | --- |
| `/stats` | GET | Password-protected HTML interface |
| `/stats/run` | POST | Start workflow (`year`, `mode`: `all` or `export`) |
| `/stats/status` | GET | Current job state and logs |
| `/stats/download` | GET | Download the most recently completed Excel export |
| `/stats/tournaments` | GET | Tournament classification page (see below) |
| `/stats/api/seasons` | GET | Seasons present in `tournament` |
| `/stats/api/tournaments` | GET | Tournament list; filters `season`, `international` (`Core`/`Zonal`/`Ignore`), `overridden=true`, `q` (ID, name or title) |
| `/stats/api/overrides` | POST | Set a manual classification: `{"ids": [...], "international": "Core", "note": "..."}` |
| `/stats/api/overrides/reset` | POST | Delete the manual classification of the given IDs: `{"ids": [...]}` |

All endpoints require HTTP Basic authentication. All POST endpoints also require the `X-CSRF-Token` header, which the pages embed automatically; requests whose `Origin` differs from the site are rejected. The token is regenerated when the service restarts, so an open page returns *„Neplatný bezpečnostní token. Obnovte stránku.“* — reload it. The implementation is in `stats_admin.py`, registered by `main.py`, with the pages in `templates/stats_admin.html` and `templates/stats_tournaments.html`.

### Tournament classification overrides

The Excel export takes each tournament's `international` value (`Core`, `Zonal`, `Ignore`) from the view `v_tournament_class`. The view applies the automatic rules from `schema_stats.sql` unless a row exists in `tournament_class_override`, in which case that manual value wins. Open **https://fivb.cz/stats/tournaments** (link *Klasifikace turnajů* on `/stats`) to review and correct classifications without SQL:

1. **Filter** by season (all imported seasons are listed, including future ones), effective classification, *Jen ruční přepisy* (only manual overrides) and free text (tournament number, name or title). Filters are kept in the URL, so reloading or saving keeps them.
2. **Review** the table: ID, season, name/title, gender (M/Ž), VIS type and label, status (10 = cancelled, 11 = postponed), effective classification, an orange **RUČNĚ** badge with the note and change time for manual overrides, and the *Data* column with the number of ranking rows / matches stored for the tournament. Orange counts mean missing source data — see below.
3. **Select** one or more tournaments explicitly with the checkboxes. Men's and women's tournaments are separate records and must each be selected.
4. **Apply**: choose Core, Zonal or Ignore, optionally type a note, click *Použít na vybrané*. The confirmation lists every ID with the old → new classification and its existing note. A typed note replaces existing notes; an empty note keeps them.
5. **Reset**: select tournaments with a manual override and click *Obnovit automatickou*. After confirmation the override (and its note) is deleted and the automatic value is shown again. Other tournaments are not affected.

Writes are atomic: if any ID in a batch does not exist (or, for reset, has no override), the server answers with the list of missing IDs and nothing is saved. Only `tournament_class_override` is written; tournament rows, VIS types, `type_label` and the automatic rules are never modified. Overrides survive repeated imports, because the tournament import upserts by `no_tournament` and overrides are stored separately. No ETL rerun and no schema migration is needed — the table and view already exist in `fivb_stats`.

**Export verification checklist** after changing classifications:

1. On `/stats`, select the season and run **Pouze Excel** (re-import is not required), then download the workbook.
2. Sheet `tournaments`: the `international` column of each changed ID shows the new value.
3. Sheets `rankings` and `matches`: rows of those tournaments carry the same new value.
4. Sheet `cze_core_matches`: Czech matches from tournaments changed to `Core` now appear; those changed away from `Core` are gone. Summaries built from this sheet change accordingly.
5. **Missing source data** is a separate problem from classification: a tournament with 0 rankings or 0 matches in the *Data* column cannot contribute to `cze_core_matches` whatever its classification. Report those IDs separately and run *Import + Excel* for that season if VIS has the data. (As of 22 December 2026, production has no 2024 season and no rows for 7575/7576.)

**Tests** (need a disposable PostgreSQL database whose name contains `test`; it is wiped by the tests):

```powershell
.venv\Scripts\python -m pip install -r requirements-dev.txt
$env:DATABASE_URL_STATS_TEST = "postgresql://postgres:<PASSWORD>@localhost:5432/fivb_stats_test"
.venv\Scripts\python -m pytest stats/tests -v
```

They cover unauthorized access, CSRF, invalid classifications, a batch with a missing ID, updates, notes, reset, persistence across a repeated tournament import and a real Excel export, using the administrator's acceptance examples as fixtures (test data only — never seeded in production).

### Operational limitations

The administrator is intentionally minimal: one Uvicorn process, one job at a time, and job state/logs kept **in process memory**. It is not a persistent job queue. **Do not restart the FastAPI service during an import** — the background thread can be terminated, and progress state will be lost. Closing or refreshing the browser alone does not stop the import while the server process remains alive. Download availability is tied to the most recently completed job in that process. The page does not keep a permanent history of runs.

Avoid running concurrent CLI imports or scheduled jobs against `fivb_stats` while a web import is active. The separate withdrawal monitor continues to use `fivb_monitor`.

### Troubleshooting

```bash
# FastAPI status and recent logs
systemctl status fivb-monitor.service --no-pager
journalctl -u fivb-monitor.service -n 100 --no-pager

# Check script dependencies
cd /opt/fivb-monitor
.venv/bin/python -c "import requests, psycopg2, dotenv, openpyxl; print('Dependencies OK')"

# Check that stats router is registered
.venv/bin/python -c "from main import app; print([r.path for r in app.routes if r.path.startswith('/stats')])"
```

If the page fails with HTTP `503`, check that `STATS_ADMIN_USER` and `STATS_ADMIN_PASSWORD` are present in the service environment. A failed ETL step stops the rest of that workflow and should be diagnosed from the displayed logs. Run `Pouze Excel` if only the export needs to be regenerated.

## 6. Updating code on Hetzner

Project root is **`/opt/fivb-monitor`**, not `~/fivb-monitor`. Always make a backup before editing live files, and verify that Git changes do not overwrite production-only `.env` values or server modifications.

The repository layout differs from the server for the FastAPI app files. Copy files to these locations (verified against the server on 22 December 2026):

| Repository | Server |
| --- | --- |
| `stats/main.py` (registers the `/stats` router) | `/opt/fivb-monitor/main.py` |
| `stats/stats_admin.py` | `/opt/fivb-monitor/stats_admin.py` |
| `stats/templates/stats_admin.html`, `stats/templates/stats_tournaments.html` | `/opt/fivb-monitor/templates/` |
| `stats/etl_tournaments.py`, `etl_rankings.py`, `etl_matches.py`, `export_excel.py`, `vis_client.py` | `/opt/fivb-monitor/stats/` |
| `fivb_scraper.py`, `api.py`, `db_store.py`, `schema_stats.sql` and other root files | `/opt/fivb-monitor/` (same name) |

The root `main.py` in the repository does **not** register the `/stats` router; never upload it over the server's `main.py`. `stats/tests/` is not deployed.

1. Back up the files you are about to replace (on the server):

   ```bash
   cd /opt/fivb-monitor
   ts=$(date +%Y%m%d-%H%M%S); mkdir -p backup/$ts
   cp -p main.py stats_admin.py templates/stats_admin.html stats/*.py backup/$ts/
   ```

2. Upload from a Windows PowerShell in the local repository (only the files that changed):

   ```powershell
   cd C:\Users\petla\Sources\fivb-monitor
   $srv = "root@91.99.24.177:/opt/fivb-monitor"
   scp .\stats\main.py .\stats\stats_admin.py "$srv/"
   scp .\stats\templates\stats_admin.html .\stats\templates\stats_tournaments.html "$srv/templates/"
   scp .\stats\etl_tournaments.py .\stats\etl_rankings.py .\stats\etl_matches.py .\stats\export_excel.py .\stats\vis_client.py "$srv/stats/"
   ```

3. Check imports and restart the service **only when no stats job is running**:

   ```bash
   cd /opt/fivb-monitor
   .venv/bin/python -m py_compile main.py stats_admin.py stats/*.py
   systemctl restart fivb-monitor.service
   systemctl status fivb-monitor.service --no-pager
   ```

Uploading Python files does not update the database schema. Coordinate changes to `schema_stats.sql` with the deployed schema and apply only reviewed migrations. The classification overrides need no migration.

The FastAPI service environment is loaded from `/opt/fivb-monitor/.env` by systemd. After changing `.env`, restart the FastAPI service **only when no stats job is running**. The statistics ETL scripts on their own also load the root `.env` file via `python-dotenv`.

## 7. Project structure

```text
/opt/fivb-monitor/
├── .env                     # credentials; never commit
├── .venv/                   # server Python environment
├── main.py                  # FastAPI routes and HTML UI
├── api.py                   # withdrawals JSON API
├── stats_admin.py           # authenticated statistics job manager
├── fivb_scraper.py          # scheduled VIS withdrawal scraper
├── db_store.py              # monitoring persistence
├── db_store_stats.py        # auxiliary statistics DB helper
├── schema.sql               # withdrawal-monitor schema
├── schema_stats.sql         # deployed statistics schema
├── stats/
│   ├── vis_client.py        # VIS XML HTTP client
│   ├── etl_tournaments.py
│   ├── etl_rankings.py
│   ├── etl_matches.py
│   ├── export_excel.py
│   └── exports/             # generated Excel files
├── templates/
│   ├── index.html
│   ├── tournament.html
│   ├── stats_admin.html
│   └── stats_tournaments.html
└── static/                  # CSS, flags, assets
```

Country flags are served from `/static/flags/ISO3.svg`, for example `/static/flags/CZE.svg`.

## 8. Security and maintenance notes

- Treat **SSH root password**, **monitor PostgreSQL password**, **statistics PostgreSQL password**, and **stats administrator password** as **four distinct credentials**.
- Never commit `.env`, database passwords, private SSH keys, or generated dumps containing secrets. Ensure `.gitignore` excludes `.env` and `.venv`.
- Publicly accessible HTTP Basic authentication is acceptable only over **HTTPS**; the `/stats` endpoint executes server-side processes, so its password must be strong and unique.
- A dedicated non-root application service account and a non-root SSH sudo account are recommended improvements; currently the service runs as `root` and SSH password login for `root` is enabled.
- Restore SSH `LogLevel INFO` after troubleshooting and review SSH password exposure to automated bots. Consider SSH keys and firewall restrictions when convenient.
- Ubuntu reported pending updates and a restart requirement on 18 October 2026. Schedule maintenance deliberately; do not reboot during an active import.

## Summary

The withdrawal monitor runs automatically; historical statistics are imported **manually** through a password-protected web page. Both features share a FastAPI deployment but use **separate PostgreSQL databases and credentials**, so normal statistics operations do not require changing the withdrawal-monitor database.

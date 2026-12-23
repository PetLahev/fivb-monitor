-- schema_stats.sql
-- Database schema for FIVB stats (tournaments, rankings, matches) + classification view

BEGIN;

-- =========================
-- Core tables
-- =========================

CREATE TABLE IF NOT EXISTS tournament (
  no_tournament        BIGINT PRIMARY KEY,
  no_event             BIGINT,
  code                 TEXT,
  status               INT,
  name                 TEXT,
  title                TEXT,
  start_date           DATE,
  start_date_qual      DATE,
  start_date_main_draw DATE,
  gender               INT,
  type                 INT,
  season               INT,
  organizer_type       INT,
  organizer_code       TEXT,
  fetched_at           TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS tournament_ranking (
  no_tournament         BIGINT NOT NULL,
  no_team               BIGINT,
  position              INT,
  rank                  INT,
  team_fed_code         TEXT,
  team_name             TEXT,
  earned_points_team    INT,
  earnings_total_team   NUMERIC,
  fetched_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
  PRIMARY KEY (no_tournament, no_team)
);

CREATE TABLE IF NOT EXISTS beach_match (
  no_match           BIGINT PRIMARY KEY,
  no_tournament      BIGINT NOT NULL,
  no_in_tournament   INT,
  local_date         DATE,
  local_time         TIME,

  round_phase        TEXT,
  round_code         TEXT,
  round_name         TEXT,
  round_bracket      TEXT,

  team_a_name        TEXT,
  no_team_a          BIGINT,
  no_player_a1       BIGINT,
  no_player_a2       BIGINT,

  team_b_name        TEXT,
  no_team_b          BIGINT,
  no_player_b1       BIGINT,
  no_player_b2       BIGINT,

  match_points_a     INT,
  match_points_b     INT,

  pts_a_set1         INT,
  pts_b_set1         INT,
  pts_a_set2         INT,
  pts_b_set2         INT,
  pts_a_set3         INT,
  pts_b_set3         INT,

  dur_set1           INT,
  dur_set2           INT,
  dur_set3           INT,

  court              TEXT,
  fetched_at         TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- =========================
-- Override classification table
-- =========================

CREATE TABLE IF NOT EXISTS tournament_class_override (
  no_tournament BIGINT PRIMARY KEY,
  international TEXT NOT NULL CHECK (international IN ('Core','Zonal','Ignore')),
  note          TEXT,
  updated_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- =========================
-- Indexes
-- =========================

CREATE INDEX IF NOT EXISTS ix_tournament_season ON tournament(season);
CREATE INDEX IF NOT EXISTS ix_tournament_type ON tournament(type);
CREATE INDEX IF NOT EXISTS ix_tournament_status ON tournament(status);
CREATE INDEX IF NOT EXISTS ix_tournament_org ON tournament(organizer_type, organizer_code);

CREATE INDEX IF NOT EXISTS ix_ranking_tournament ON tournament_ranking(no_tournament);
CREATE INDEX IF NOT EXISTS ix_ranking_fed ON tournament_ranking(team_fed_code);

CREATE INDEX IF NOT EXISTS ix_match_tournament ON beach_match(no_tournament);
CREATE INDEX IF NOT EXISTS ix_match_date ON beach_match(local_date);

-- Optional foreign keys (enable if you want stronger integrity)
-- ALTER TABLE tournament_ranking
--   ADD CONSTRAINT fk_ranking_tournament
--   FOREIGN KEY (no_tournament) REFERENCES tournament(no_tournament) ON DELETE CASCADE;
--
-- ALTER TABLE beach_match
--   ADD CONSTRAINT fk_match_tournament
--   FOREIGN KEY (no_tournament) REFERENCES tournament(no_tournament) ON DELETE CASCADE;

-- =========================
-- View: v_tournament_class
-- =========================

CREATE OR REPLACE VIEW v_tournament_class AS
SELECT
  t.*,

  COALESCE(o.international,
    CASE
      -- Cancelled / Postponed
      WHEN t.status IN (10, 11) THEN 'Ignore'

      -- Explicit Zonal by type
      WHEN t.type = 34 THEN 'Zonal'

      -- Zonal tokens in name/title (EU zones + BVA + SCA)
      WHEN (
        t.title ILIKE '%MEVZA%' OR t.name ILIKE '%MEVZA%' OR
        t.title ILIKE '%NEVZA%' OR t.name ILIKE '%NEVZA%' OR
        t.title ILIKE '%WEVZA%' OR t.name ILIKE '%WEVZA%' OR
        t.title ILIKE '%EEVZA%' OR t.name ILIKE '%EEVZA%' OR
        t.title ILIKE '%BVA%'   OR t.name ILIKE '%BVA%'   OR
        t.title ILIKE '%SCA%'   OR t.name ILIKE '%SCA%'
      ) THEN 'Zonal'

      -- Non-European continental senior events (avoid CSV/CAVB/AVC/NORCECA contaminating "type=7")
      WHEN (
        t.title ILIKE '%CAVB%' OR
        t.title ILIKE '%CSV%'  OR
        t.title ILIKE '%AVC%'  OR
        t.title ILIKE '%NORCECA%'
      ) THEN 'Ignore'

      -- Always CORE: World-level / ProTour
      WHEN t.type IN (4, 26, 51, 52, 53) THEN 'Core'

      -- European Championships (Senior) ONLY when CEV
      WHEN t.type = 7
           AND t.organizer_type = 2
           AND t.organizer_code = 'CEV'
        THEN 'Core'

      -- European continental youth ONLY when CEV (incl. U22 type=22)
      WHEN t.type IN (22, 23, 24, 25, 27)
           AND t.organizer_type = 2
           AND t.organizer_code = 'CEV'
        THEN 'Core'

      ELSE 'Ignore'
    END
  ) AS international,

  CASE t.type
    WHEN 51 THEN 'Pro Tour – Elite'
    WHEN 52 THEN 'Pro Tour – Challenge'
    WHEN 53 THEN 'Pro Tour –  Futures'
    WHEN 4  THEN 'World Championships (Senior)'
    WHEN 26 THEN 'World Championships U21'
    WHEN 7  THEN 'Continental Championships (Senior)'
    WHEN 34 THEN 'Zonal Tour / Zonal Championships'
    WHEN 22 THEN 'Continental Championships U22'
    WHEN 23 THEN 'Continental Championships U20'
    WHEN 24 THEN 'Continental Championships U18'
    WHEN 25 THEN 'Continental Championships U19'
    WHEN 27 THEN 'Continental Championships U22'
    ELSE COALESCE(t.type::text, 'Unknown')
  END AS type_label

FROM tournament t
LEFT JOIN tournament_class_override o
  ON o.no_tournament = t.no_tournament;

COMMIT;

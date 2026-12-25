-- migrations/stats/003_youth_olympic_games.sql  (issue #9)
--
-- v_tournament_class: VIS type 43 ("YouthOlympicGames", e.g. MYOG2026) gets the label
-- 'Youth Olympic Games' and is Core, unless organised by a confederation
-- (organizer_type 2): those are regional qualifiers and stay 'Ignore'.
-- Before: 'Ignore' / label '43'. Manual overrides still win and are kept.
-- No table changes, same view columns.
--
-- Requires 001_type_label_overrides.sql; includes the rules from 002. Repeatable.
-- Run as the owner of the tables (fivb_stats_user), see README.
--   psql "$DATABASE_URL_STATS" -v ON_ERROR_STOP=1 -f migrations/stats/003_youth_olympic_games.sql
-- Rollback: migrations/stats/003_youth_olympic_games_rollback.sql

BEGIN;

CREATE OR REPLACE VIEW v_tournament_class AS
SELECT
  t.*,

  -- Effective values: a manual override wins over the automatic rules, per field.
  COALESCE(o.international, a.international_auto) AS international,
  COALESCE(o.type_label, a.type_label_auto) AS type_label,

  -- Automatic values and manual indicators (appended; existing columns keep their order).
  a.international_auto,
  a.type_label_auto,
  (o.international IS NOT NULL) AS international_overridden,
  (o.type_label IS NOT NULL) AS type_label_overridden

FROM tournament t
CROSS JOIN LATERAL (
  SELECT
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

      -- Always CORE: World-level / ProTour / Olympic Games (5) / Pro Tour Finals (54)
      -- / U18 (14, VIS "YouthWorldChamp") and U19 (27, VIS "WorldChampU19") World Championships
      WHEN t.type IN (4, 5, 14, 26, 27, 51, 52, 53, 54) THEN 'Core'

      -- Youth Olympic Games (43), except qualifiers: VIS also files regional qualifiers
      -- under type 43, organised by a confederation (organizer_type 2)
      WHEN t.type = 43
           AND t.organizer_type IS DISTINCT FROM 2
        THEN 'Core'

      -- European Championships (Senior) ONLY when CEV
      WHEN t.type = 7
           AND t.organizer_type = 2
           AND t.organizer_code = 'CEV'
        THEN 'Core'

      -- European continental youth ONLY when CEV (incl. U22 type=22)
      WHEN t.type IN (22, 23, 24, 25)
           AND t.organizer_type = 2
           AND t.organizer_code = 'CEV'
        THEN 'Core'

      ELSE 'Ignore'
    END AS international_auto,

    CASE t.type
      WHEN 51 THEN 'Pro Tour – Elite'
      WHEN 52 THEN 'Pro Tour – Challenge'
      WHEN 53 THEN 'Pro Tour –  Futures'
      WHEN 54 THEN 'Pro Tour – Finals'
      WHEN 5  THEN 'Olympic Games'
      WHEN 43 THEN 'Youth Olympic Games'
      WHEN 4  THEN 'World Championships (Senior)'
      WHEN 26 THEN 'World Championships U21'
      WHEN 14 THEN 'World Championships U18'
      WHEN 7  THEN 'Continental Championships (Senior)'
      WHEN 34 THEN 'Zonal Tour / Zonal Championships'
      WHEN 22 THEN 'Continental Championships U22'
      WHEN 23 THEN 'Continental Championships U20'
      WHEN 24 THEN 'Continental Championships U18'
      WHEN 25 THEN 'Continental Championships U19'
      WHEN 27 THEN 'World Championships U19'
      ELSE COALESCE(t.type::text, 'Unknown')
    END AS type_label_auto
) a
LEFT JOIN tournament_class_override o
  ON o.no_tournament = t.no_tournament;

COMMIT;

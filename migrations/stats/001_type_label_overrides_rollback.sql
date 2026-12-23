-- migrations/stats/001_type_label_overrides_rollback.sql  (issue #3)
--
-- Restores the schema from before 001_type_label_overrides.sql.
-- DATA LOSS: manual type_label corrections are dropped, and rows that only
-- correct the label (international IS NULL) are deleted. Back up first (README).
-- Classification overrides and their notes are kept.
--
-- Run as the owner of the tables (fivb_stats_user), so the recreated view keeps its owner.
--   psql "$DATABASE_URL_STATS" -v ON_ERROR_STOP=1 -f migrations/stats/001_type_label_overrides_rollback.sql

BEGIN;

-- Columns are removed from the view, so it must be dropped and recreated.
DROP VIEW IF EXISTS v_tournament_class;

DELETE FROM tournament_class_override WHERE international IS NULL;
ALTER TABLE tournament_class_override DROP CONSTRAINT IF EXISTS tournament_class_override_has_value;
ALTER TABLE tournament_class_override DROP CONSTRAINT IF EXISTS tournament_class_override_type_label_check;
ALTER TABLE tournament_class_override DROP COLUMN IF EXISTS type_label;
ALTER TABLE tournament_class_override ALTER COLUMN international SET NOT NULL;

CREATE VIEW v_tournament_class AS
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

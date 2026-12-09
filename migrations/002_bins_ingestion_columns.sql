-- 002_bins_ingestion_columns.sql: make the schema match what app.py writes.
--
-- /api/send (simulator) and /api/real_bin (physical bin) write
-- bins.simulated_bin_id and bins.working_status, store fill statuses such as
-- 'good' / 'near_full' / 'full', and insert collections without a collector.
-- The schema dump (ttt_db_new.sql) predates those columns. Every statement is
-- conditional, so on a database that already has them nothing changes.

ALTER TABLE public.bins
    ADD COLUMN IF NOT EXISTS simulated_bin_id integer,
    ADD COLUMN IF NOT EXISTS working_status   boolean;

-- One row per simulated/sensor bin id (the code looks bins up by it).
CREATE UNIQUE INDEX IF NOT EXISTS bins_simulated_bin_id_key ON public.bins (simulated_bin_id);

-- The old check only allowed 'active' / 'inactive' / 'maintenance', which
-- rejects every status the ingestion code writes.
ALTER TABLE public.bins DROP CONSTRAINT IF EXISTS bins_status_check;

-- /api/send records collections without a collector.
ALTER TABLE public.collections ALTER COLUMN collector_id DROP NOT NULL;

-- The dashboard reads the latest reading time per bin.
CREATE INDEX IF NOT EXISTS measurements_bin_id_measured_at_idx
    ON public.measurements (bin_id, measured_at DESC);

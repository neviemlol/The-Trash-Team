-- 001_auth.sql: sign-in, registration and sessions.
--
-- Additive and data-preserving. It reuses the existing public.users table
-- (referenced by collections.collector_id) instead of creating a new one.
-- Existing rows keep their user_id, email, password_hash and name.
-- Apply with:  python migrate.py   (runs inside one transaction)

-- 1. users: first/last name, citizen role, case-insensitive unique email ----

ALTER TABLE public.users
    ADD COLUMN IF NOT EXISTS first_name varchar(100),
    ADD COLUMN IF NOT EXISTS last_name  varchar(100),
    ADD COLUMN IF NOT EXISTS created_at timestamptz NOT NULL DEFAULT now();

-- Backfill names for existing rows from the legacy "name" column.
-- "name" stays (NOT NULL) and keeps being written as "First Last".
UPDATE public.users
   SET first_name = COALESCE(NULLIF(split_part(btrim(name), ' ', 1), ''), btrim(name)),
       last_name  = btrim(substr(btrim(name), length(split_part(btrim(name), ' ', 1)) + 1))
 WHERE first_name IS NULL OR last_name IS NULL;

-- The app calls ordinary users "citizens"; the old schema called them "residents".
ALTER TABLE public.users DROP CONSTRAINT IF EXISTS users_role_check;
UPDATE public.users SET role = 'citizen' WHERE role = 'resident';
ALTER TABLE public.users
    ADD CONSTRAINT users_role_check CHECK (role IN ('citizen', 'collector'));

-- The app stores emails trimmed and lower-cased. Older rows may differ in case,
-- so uniqueness is also enforced on lower(email). If two existing rows differ
-- only by case this statement fails and the whole migration rolls back:
-- resolve the duplicate manually, then re-run.
CREATE UNIQUE INDEX IF NOT EXISTS users_email_lower_key ON public.users (lower(email));

-- 2. server-side sessions (the cookie carries a random token; only its SHA-256 is stored)

CREATE TABLE IF NOT EXISTS public.user_sessions (
    token_hash  bytea       PRIMARY KEY,
    user_id     bigint      NOT NULL REFERENCES public.users(user_id) ON DELETE CASCADE,
    csrf_token  text        NOT NULL,
    created_at  timestamptz NOT NULL DEFAULT now(),
    expires_at  timestamptz NOT NULL
);
CREATE INDEX IF NOT EXISTS user_sessions_user_id_idx    ON public.user_sessions (user_id);
CREATE INDEX IF NOT EXISTS user_sessions_expires_at_idx ON public.user_sessions (expires_at);

-- 3. incorrect collector admin-key attempts, per normalized email ----------
-- Rows are locked with SELECT ... FOR UPDATE, so concurrent requests for the
-- same email are serialized and cannot exceed three failures.

CREATE TABLE IF NOT EXISTS public.collector_key_attempts (
    email            varchar(254) PRIMARY KEY,
    failed_attempts  smallint     NOT NULL DEFAULT 0
                     CHECK (failed_attempts BETWEEN 0 AND 3),
    locked_at        timestamptz,
    last_failed_at   timestamptz,
    CHECK ((failed_attempts >= 3) = (locked_at IS NOT NULL))
);

-- 4. fixed-window rate-limit counters (shared by all server processes) -----

CREATE TABLE IF NOT EXISTS public.auth_rate_limits (
    bucket        varchar(40)  NOT NULL,
    subject       varchar(255) NOT NULL,
    window_start  timestamptz  NOT NULL,
    hits          integer      NOT NULL DEFAULT 0,
    PRIMARY KEY (bucket, subject, window_start)
);
CREATE INDEX IF NOT EXISTS auth_rate_limits_window_idx ON public.auth_rate_limits (window_start);

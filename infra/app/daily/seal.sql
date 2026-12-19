BEGIN;
SET LOCAL lock_timeout = '2s';
ALTER ROLE vf_writer NOLOGIN;
DO $guard$
BEGIN
    IF EXISTS (SELECT FROM pg_stat_activity WHERE usename = 'vf_writer')
    THEN RAISE EXCEPTION 'Writer has not settled'; END IF;
END;
$guard$;
REVOKE UPDATE (id) ON public.projects, public.investigation_versions FROM vf_writer;
REVOKE ALL ON ALL TABLES IN SCHEMA public FROM vf_writer;
REVOKE ALL ON SCHEMA public FROM vf_writer;
REVOKE ALL ON DATABASE veriforge FROM vf_writer;
ALTER ROLE vf_reader LOGIN;
COMMIT;

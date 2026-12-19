-- Run only in this workspace after initialization or isolated restore.
BEGIN;
SET LOCAL lock_timeout = '2s';
DO $guard$
BEGIN
    IF current_database() <> 'veriforge'
       OR current_setting('server_version_num')::int / 10000 <> 16
       OR current_setting('listen_addresses') <> ''
       OR ARRAY(SELECT version_num::text FROM public.alembic_version) <> ARRAY['15edarepairjobs']
    THEN RAISE EXCEPTION 'Unexpected daily database'; END IF;
END;
$guard$;
CREATE ROLE vf_writer LOGIN NOINHERIT CONNECTION LIMIT 1;
CREATE ROLE vf_reader NOLOGIN NOINHERIT;
ALTER ROLE vf_reader SET default_transaction_read_only = on;
REVOKE ALL ON DATABASE veriforge FROM PUBLIC;
REVOKE ALL ON SCHEMA public FROM PUBLIC;
GRANT CONNECT ON DATABASE veriforge TO vf_writer, vf_reader;
GRANT USAGE ON SCHEMA public TO vf_writer, vf_reader;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO vf_writer, vf_reader;
GRANT INSERT ON public.projects, public.investigations, public.investigation_versions,
                public.investigation_artifacts TO vf_writer;
GRANT UPDATE (id) ON public.projects, public.investigation_versions TO vf_writer;
COMMIT;

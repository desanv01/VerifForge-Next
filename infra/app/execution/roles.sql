BEGIN;
REVOKE ALL ON DATABASE veriforge FROM PUBLIC;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
CREATE ROLE vf_api NOLOGIN;
CREATE ROLE vf_worker NOLOGIN;
CREATE ROLE vf_history LOGIN;
ALTER ROLE vf_history SET default_transaction_read_only=on;
GRANT CONNECT ON DATABASE veriforge TO vf_api, vf_worker, vf_history;
GRANT USAGE ON SCHEMA public TO vf_api, vf_worker, vf_history;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO vf_api, vf_worker, vf_history;
GRANT INSERT ON campaigns, attempts, dispatches, run_events, experiments,
    attempt_experiments, replay_links, evidence_exports TO vf_api;
GRANT UPDATE ON campaigns, attempts, evidence_exports TO vf_api;
GRANT UPDATE ON campaigns, attempts, dispatches, evidence_exports TO vf_worker;
GRANT INSERT ON run_events, findings TO vf_worker;
COMMIT;

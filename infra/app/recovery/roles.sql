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
GRANT INSERT ON campaigns, attempts, dispatches, experiments,
    attempt_experiments, evidence_exports TO vf_api;
GRANT INSERT ON recovery_events, run_events TO vf_api, vf_worker;
GRANT INSERT ON findings TO vf_worker;
GRANT UPDATE (execution_status, verdict, version, updated_at, event_sequence)
    ON campaigns TO vf_api, vf_worker;
GRANT UPDATE (execution_status, lease, finished_at) ON attempts TO vf_api;
GRANT UPDATE (execution_status, verdict, result, finished_at, heartbeat_at) ON attempts TO vf_worker;
GRANT UPDATE ON dispatches, evidence_exports TO vf_worker;
GRANT UPDATE (state, version, generation, original_id, replacement_id,
    recovery_of, export_id, expires_at) ON recovery_cases TO vf_api;
GRANT UPDATE (state, version, delivery, export_delivery) ON recovery_cases TO vf_worker;
COMMIT;

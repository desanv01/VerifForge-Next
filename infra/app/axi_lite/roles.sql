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

-- Only the API reserves cases. The worker starts each reserved campaign in turn.
GRANT INSERT ON campaigns, experiments, replay_links, evidence_exports,
    repair_jobs, repair_cases TO vf_api;
GRANT INSERT ON attempts, attempt_experiments, dispatches, run_events TO vf_api, vf_worker;
GRANT INSERT ON findings TO vf_worker;
GRANT UPDATE (execution_status, verdict, version, event_sequence, updated_at)
    ON campaigns TO vf_api, vf_worker;
GRANT UPDATE (execution_status, lease, finished_at) ON attempts TO vf_api, vf_worker;
GRANT UPDATE (verdict, result, heartbeat_at) ON attempts TO vf_worker;
GRANT UPDATE (error, sent_at) ON dispatches TO vf_worker;
GRANT UPDATE (status, lease, finished_at) ON evidence_exports TO vf_api, vf_worker;
GRANT UPDATE (sent_at, started_at, sha256, size_bytes, error_type) ON evidence_exports TO vf_worker;
GRANT UPDATE (status, reason, version, active_case_id, cleanup_status, updated_at, report, report_hash)
    ON repair_jobs TO vf_api, vf_worker;
GRANT UPDATE (next_ordinal, reserved_cycles, reserved_bytes) ON repair_jobs TO vf_api;
GRANT UPDATE (status, attempt_id, execution_lease) ON repair_cases TO vf_api, vf_worker;
GRANT UPDATE (result, result_hash) ON repair_cases TO vf_worker;
COMMIT;

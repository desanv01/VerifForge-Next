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
    repair_jobs TO vf_api;
GRANT INSERT ON attempt_experiments, dispatches, run_events TO vf_api, vf_worker;
-- A result can only be published by the worker on a reserved row. The ORM
-- omits unset JSON but sends SQL NULL for nullable string and timestamp fields.
GRANT INSERT (id, campaign_id, lease, execution_status, verdict, heartbeat_at, created_at, finished_at)
    ON attempts TO vf_api, vf_worker;
GRANT INSERT (id, job_id, ordinal, role, label, plan, plan_hash, campaign_id, experiment_id,
              attempt_id, execution_lease, status, result_hash, accepted_progress)
    ON repair_cases TO vf_api;
CREATE OR REPLACE FUNCTION vf_require_empty_reservation() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'A new study reservation must be empty' USING ERRCODE = '42501';
END;
$$;
CREATE OR REPLACE TRIGGER vf_queued_attempt BEFORE INSERT ON attempts
    FOR EACH ROW WHEN (NEW.execution_status IS DISTINCT FROM 'queued' OR NEW.verdict IS NOT NULL
        OR NEW.heartbeat_at IS NOT NULL OR NEW.finished_at IS NOT NULL OR NEW.result IS NOT NULL)
    EXECUTE FUNCTION vf_require_empty_reservation();
CREATE OR REPLACE TRIGGER vf_planned_case BEFORE INSERT ON repair_cases
    FOR EACH ROW WHEN (NEW.status IS DISTINCT FROM 'planned' OR NEW.result_hash IS NOT NULL
        OR NEW.accepted_progress OR NEW.attempt_id IS NOT NULL OR NEW.execution_lease IS NOT NULL
        OR NEW.result IS NOT NULL)
    EXECUTE FUNCTION vf_require_empty_reservation();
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

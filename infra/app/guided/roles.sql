-- Applied after either a fresh schema-v1 or a no-ACL restore, with writers sealed.
BEGIN;
REVOKE ALL ON DATABASE veriforge FROM PUBLIC;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
CREATE ROLE vf_api NOLOGIN;
CREATE ROLE vf_worker NOLOGIN;
CREATE ROLE vf_guided NOLOGIN;
CREATE ROLE vf_history LOGIN;
ALTER ROLE vf_history SET default_transaction_read_only=on;
GRANT CONNECT ON DATABASE veriforge TO vf_api, vf_worker, vf_guided, vf_history;
GRANT USAGE ON SCHEMA public TO vf_api, vf_worker, vf_guided, vf_history;

GRANT SELECT ON projects, contracts, campaigns, attempts, dispatches, run_events,
    experiments, attempt_experiments, findings, replay_links, evidence_exports
    TO vf_api, vf_worker, vf_history, vf_guided;
GRANT SELECT ON planner_states, repair_jobs, repair_cases, eda_repair_jobs TO vf_worker;
GRANT INSERT ON campaigns, attempts, dispatches, run_events, experiments,
    attempt_experiments, replay_links, evidence_exports TO vf_api;
GRANT UPDATE (version,event_sequence,execution_status,updated_at) ON campaigns TO vf_api;
GRANT UPDATE (execution_status,lease,finished_at) ON attempts TO vf_api;
GRANT UPDATE (status,lease,finished_at) ON evidence_exports TO vf_api;
GRANT UPDATE ON campaigns, attempts, dispatches, evidence_exports TO vf_worker;
GRANT INSERT ON run_events, findings TO vf_worker;

GRANT SELECT ON guided_slot, guided_investigations, guided_proposals, guided_runs,
    guided_feedback, guided_events TO vf_api, vf_history, vf_guided;
GRANT SELECT (id, investigation_id, round, state, generation, sha256, preview,
    feedback_id, feedback_sha256, created_at, expires_at, invoked_at, invocation,
    reason, usage, identity, response_sha256) ON guided_calls TO vf_api, vf_history;
GRANT INSERT ON guided_investigations, guided_runs, guided_feedback TO vf_api;
GRANT INSERT ON guided_proposals, guided_events TO vf_api, vf_guided;
GRANT INSERT (id, investigation_id, round, generation, sha256, preview,
    feedback_id, feedback_sha256, created_at, expires_at) ON guided_calls TO vf_api;
GRANT UPDATE (state) ON guided_calls TO vf_api;
GRANT SELECT ON guided_calls TO vf_guided;
GRANT UPDATE (state, owner_hash, invoked_at, invocation, receipt, reason, usage,
    identity, response_sha256) ON guided_calls TO vf_guided;
COMMIT;

-- Install after schema creation or a cold restore. The controller enables
-- writer login only during an explicitly opened execution session.
BEGIN;
REVOKE ALL ON DATABASE veriforge FROM PUBLIC;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
CREATE ROLE vf_api NOLOGIN;
CREATE ROLE vf_worker NOLOGIN;
CREATE ROLE vf_history LOGIN;
ALTER ROLE vf_history SET default_transaction_read_only=on;
GRANT CONNECT ON DATABASE veriforge TO vf_api, vf_worker, vf_history;
GRANT USAGE ON SCHEMA public TO vf_api, vf_worker, vf_history;
GRANT SELECT ON riscv_slot, riscv_jobs, riscv_cases, riscv_events, riscv_versions,
    riscv_artifacts TO vf_api, vf_worker, vf_history;
GRANT INSERT (id, workspace_id, generation, release_id, app_release, ordinal,
    profile, preview_sha256, created_at, deadline) ON riscv_jobs TO vf_api;
GRANT INSERT (job_id, name, ordinal, campaign_id, attempt_id, parent_attempt_id)
    ON riscv_cases TO vf_api;
GRANT UPDATE (status) ON riscv_jobs TO vf_api;
GRANT INSERT ON riscv_events TO vf_api, vf_worker;
GRANT UPDATE (status, lease, heartbeat_at, sent_at, dispatch_error, outcome, reason,
    finished_at) ON riscv_jobs TO vf_worker;
GRANT UPDATE (status, summary) ON riscv_cases TO vf_worker;
GRANT INSERT ON riscv_versions, riscv_artifacts TO vf_worker;
COMMIT;

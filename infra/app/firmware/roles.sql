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
GRANT SELECT ON firmware_slot, firmware_jobs, firmware_cases, firmware_events, firmware_versions,
    firmware_artifacts, firmware_reviews TO vf_api, vf_worker, vf_history;
GRANT INSERT (id, workspace_id, generation, release_id, app_release, ordinal,
    operation, parent_job_id, parent_version_id, parent_attempt_id, parent_report_sha256,
    profile, preview_sha256, created_at, deadline) ON firmware_jobs TO vf_api;
GRANT INSERT (job_id, name, ordinal, campaign_id, attempt_id, parent_attempt_id)
    ON firmware_cases TO vf_api;
GRANT INSERT ON firmware_reviews TO vf_api;
GRANT UPDATE (status) ON firmware_jobs TO vf_api;
GRANT INSERT ON firmware_events TO vf_api, vf_worker;
GRANT UPDATE (status, lease, heartbeat_at, sent_at, dispatch_error, outcome, reason,
    finished_at) ON firmware_jobs TO vf_worker;
GRANT UPDATE (status, summary) ON firmware_cases TO vf_worker;
GRANT INSERT ON firmware_versions, firmware_artifacts TO vf_worker;
COMMIT;

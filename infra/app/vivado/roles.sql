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
GRANT UPDATE(version) ON vivado_studies TO vf_api, vf_worker;
GRANT INSERT ON vivado_grants, vivado_requests, vivado_decisions TO vf_api;
GRANT INSERT(id,study_id,stage,parent_id,request_key,workspace_id,generation)
    ON vivado_attempts TO vf_api;
GRANT INSERT(seq,attempt_id,action) ON vivado_events TO vf_api, vf_worker;
GRANT INSERT(attempt_id,publication,name,size,sha256,body) ON vivado_files TO vf_api, vf_worker;
GRANT UPDATE(status,finished_at) ON vivado_attempts TO vf_api, vf_worker;
GRANT UPDATE(job_id,lease,started_at,heartbeat_at) ON vivado_attempts TO vf_worker;
COMMIT;

-- Isolated local execution. Existing investigation_versions are exclusively
-- recorded imports and the ordinary campaign catalog is for RTL fixtures.
BEGIN;
DO $$
BEGIN
    IF (SELECT version_num FROM alembic_version) IS DISTINCT FROM '15edarepairjobs' THEN
        RAISE EXCEPTION 'RISC-V studies require schema 15';
    END IF;
END $$;
CREATE TABLE riscv_slot (
    id integer PRIMARY KEY CHECK (id=1),
    version integer NOT NULL CHECK (version=1),
    workspace_id text NOT NULL UNIQUE CHECK (workspace_id ~ '^[0-9a-f]{32}$')
);
INSERT INTO riscv_slot VALUES (1,1,current_setting('vf.riscv_workspace'));

-- The queue intent, claim and expiry belong to one indivisible four-case job.
CREATE TABLE riscv_jobs (
    id text PRIMARY KEY,
    workspace_id text NOT NULL REFERENCES riscv_slot(workspace_id),
    generation text NOT NULL CHECK (generation ~ '^[0-9a-f]{32}$'),
    release_id text NOT NULL CHECK (release_id ~ '^sha256:[0-9a-f]{64}$'),
    app_release text NOT NULL CHECK (app_release ~ '^[0-9a-f]{40}$'),
    ordinal integer NOT NULL UNIQUE CHECK (ordinal>0),
    profile json NOT NULL CHECK (profile->>'schema_version'='riscv.study.v1'),
    preview_sha256 text NOT NULL CHECK (preview_sha256 ~ '^[0-9a-f]{64}$'),
    created_at bigint NOT NULL, deadline bigint NOT NULL CHECK (deadline=created_at+600),
    status text NOT NULL DEFAULT 'queued' CHECK (status IN ('queued','running','cancelling',
        'cancelled','completed','failed','interrupted','timed_out')),
    sent_at bigint, dispatch_error text, lease text UNIQUE, heartbeat_at bigint,
    outcome text NOT NULL DEFAULT 'inconclusive' CHECK (outcome IN ('accepted','rejected','inconclusive')),
    reason text, finished_at bigint,
    CHECK ((finished_at IS NULL)=(status IN ('queued','running','cancelling'))),
    CHECK ((lease IS NULL)=(heartbeat_at IS NULL)),
    CHECK (status<>'running' OR lease IS NOT NULL),
    CHECK (finished_at IS NULL OR lease IS NULL),
    CHECK ((status='completed')=(outcome='accepted'))
);
CREATE UNIQUE INDEX riscv_one_active ON riscv_jobs ((1)) WHERE finished_at IS NULL;

-- Exactly one campaign and attempt per ordered slot. Both replay FKs point
-- to this same job's control. A manual rerun always creates four new IDs.
CREATE TABLE riscv_cases (
    job_id text NOT NULL REFERENCES riscv_jobs(id),
    name text NOT NULL, ordinal integer NOT NULL CHECK (ordinal BETWEEN 1 AND 4),
    campaign_id text NOT NULL UNIQUE, attempt_id text NOT NULL UNIQUE,
    parent_attempt_id text, parent_name text NOT NULL DEFAULT 'control' CHECK (parent_name='control'),
    status text NOT NULL DEFAULT 'queued' CHECK (status IN ('queued','running','completed','failed','cancelled','skipped')),
    summary json,
    PRIMARY KEY (job_id,name), UNIQUE (job_id,ordinal), UNIQUE (job_id,name,attempt_id),
    CHECK (name=(ARRAY['control','mutant','control-replay','control-saved-replay'])[ordinal]),
    CHECK ((ordinal>2)=(parent_attempt_id IS NOT NULL)),
    FOREIGN KEY (job_id,parent_name,parent_attempt_id) REFERENCES riscv_cases(job_id,name,attempt_id)
);
CREATE TABLE riscv_events (
    job_id text NOT NULL REFERENCES riscv_jobs(id), revision integer NOT NULL CHECK (revision>0),
    kind text NOT NULL, name text, created_at bigint NOT NULL, reason text,
    request_key text UNIQUE, request_hash text,
    PRIMARY KEY (job_id,revision),
    FOREIGN KEY (job_id,name) REFERENCES riscv_cases(job_id,name),
    CHECK ((request_key IS NULL)=(request_hash IS NULL))
);
CREATE TABLE riscv_versions (
    job_id text PRIMARY KEY REFERENCES riscv_jobs(id), id text UNIQUE NOT NULL,
    report_sha256 text NOT NULL, manifest_sha256 text NOT NULL, export_sha256 text NOT NULL,
    UNIQUE (job_id,id)
);
CREATE TABLE riscv_artifacts (
    id text PRIMARY KEY, job_id text NOT NULL, version_id text NOT NULL,
    name text, path text NOT NULL, sha256 text NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
    size bigint NOT NULL CHECK (size BETWEEN 0 AND 41943040),
    UNIQUE (job_id,path),
    FOREIGN KEY (job_id,version_id) REFERENCES riscv_versions(job_id,id),
    FOREIGN KEY (job_id,name) REFERENCES riscv_cases(job_id,name),
    CHECK ((name IS NULL AND path IN ('report.json','manifest.json','export.zip'))
        OR (name IS NOT NULL AND split_part(path,'/',1)=name))
);

CREATE FUNCTION riscv_transition() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_TABLE_NAME='riscv_jobs' THEN
        IF OLD.finished_at IS NOT NULL OR
           (current_user='vf_api' AND NOT (OLD.status IN ('queued','running') AND NEW.status='cancelling')) THEN
            RAISE EXCEPTION 'Invalid RISC-V job transition';
        END IF;
    ELSIF TG_TABLE_NAME='riscv_events' THEN
        IF (current_user='vf_api') <> (NEW.kind IN ('approved','cancel_requested'))
           OR (current_user='vf_api') <> (NEW.request_key IS NOT NULL)
           OR (current_user='vf_api' AND NOT EXISTS (
               SELECT FROM public.riscv_jobs j WHERE j.id=NEW.job_id AND j.finished_at IS NULL
           )) THEN
            RAISE EXCEPTION 'Invalid RISC-V event authority';
        END IF;
    ELSIF NOT EXISTS (SELECT FROM public.riscv_jobs j WHERE j.id=NEW.job_id AND j.finished_at IS NULL) THEN
        RAISE EXCEPTION 'RISC-V study is already sealed';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER riscv_authority BEFORE UPDATE ON riscv_jobs FOR EACH ROW EXECUTE FUNCTION riscv_transition();
CREATE TRIGGER riscv_event BEFORE INSERT ON riscv_events FOR EACH ROW EXECUTE FUNCTION riscv_transition();
CREATE TRIGGER riscv_case BEFORE INSERT OR UPDATE ON riscv_cases FOR EACH ROW EXECUTE FUNCTION riscv_transition();
CREATE TRIGGER riscv_version BEFORE INSERT ON riscv_versions FOR EACH ROW EXECUTE FUNCTION riscv_transition();
CREATE TRIGGER riscv_file BEFORE INSERT ON riscv_artifacts FOR EACH ROW EXECUTE FUNCTION riscv_transition();
COMMIT;

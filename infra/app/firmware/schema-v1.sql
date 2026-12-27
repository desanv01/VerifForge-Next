-- Isolated local execution. Existing investigation_versions are exclusively
-- recorded imports and the ordinary campaign catalog is for RTL fixtures.
BEGIN;
DO $$
BEGIN
    IF (SELECT version_num FROM alembic_version) IS DISTINCT FROM '15edarepairjobs' THEN
        RAISE EXCEPTION 'Firmware MMIO studies require schema 15';
    END IF;
END $$;
CREATE TABLE firmware_slot (
    id integer PRIMARY KEY CHECK (id=1),
    version integer NOT NULL CHECK (version=1),
    workspace_id text NOT NULL UNIQUE CHECK (workspace_id ~ '^[0-9a-f]{32}$')
);
INSERT INTO firmware_slot VALUES (1,1,current_setting('vf.firmware_workspace'));

-- The queue intent, claim and expiry belong to one indivisible job.
CREATE TABLE firmware_jobs (
    id text PRIMARY KEY,
    workspace_id text NOT NULL REFERENCES firmware_slot(workspace_id),
    generation text NOT NULL CHECK (generation ~ '^[0-9a-f]{32}$'),
    release_id text NOT NULL CHECK (release_id ~ '^sha256:[0-9a-f]{64}$'),
    app_release text NOT NULL CHECK (app_release ~ '^[0-9a-f]{40}$'),
    ordinal integer NOT NULL UNIQUE CHECK (ordinal>0),
    operation text NOT NULL CHECK (operation IN ('reproduce','validate')),
    parent_job_id text, parent_version_id text, parent_attempt_id text, parent_report_sha256 text,
    CHECK (num_nonnulls(parent_job_id,parent_version_id,parent_attempt_id,parent_report_sha256)
           = CASE operation WHEN 'validate' THEN 4 ELSE 0 END),
    CHECK (parent_job_id <> id),
    profile json NOT NULL CHECK ((profile->>'schema_version') IS NOT DISTINCT FROM 'firmware.study.v1'),
    preview_sha256 text NOT NULL CHECK (preview_sha256 ~ '^[0-9a-f]{64}$'),
    created_at bigint NOT NULL, deadline bigint NOT NULL CHECK (deadline=created_at + CASE operation WHEN 'reproduce' THEN 420 ELSE 960 END),
    status text NOT NULL DEFAULT 'queued' CHECK (status IN ('queued','running','cancelling',
        'cancelled','completed','failed','interrupted','timed_out')),
    sent_at bigint, dispatch_error text, lease text UNIQUE, heartbeat_at bigint,
    outcome text NOT NULL DEFAULT 'inconclusive' CHECK (outcome IN ('reproduced','eligible','rejected','inconclusive')),
    reason text, finished_at bigint,
    CHECK ((finished_at IS NULL)=(status IN ('queued','running','cancelling'))),
    CHECK ((lease IS NULL)=(heartbeat_at IS NULL)),
    CHECK (status<>'running' OR lease IS NOT NULL),
    CHECK (finished_at IS NULL OR lease IS NULL),
    CHECK ((status='completed')=(outcome IN ('reproduced','eligible'))),
    CHECK (outcome <> 'reproduced' OR operation='reproduce'),
    CHECK (outcome <> 'eligible' OR operation='validate')
);
CREATE UNIQUE INDEX firmware_one_active ON firmware_jobs ((1)) WHERE finished_at IS NULL;

CREATE TABLE firmware_cases (
    job_id text NOT NULL REFERENCES firmware_jobs(id),
    name text NOT NULL, ordinal integer NOT NULL CHECK (ordinal BETWEEN 1 AND 5),
    campaign_id text NOT NULL UNIQUE, attempt_id text NOT NULL UNIQUE,
    parent_attempt_id text REFERENCES firmware_cases(attempt_id),
    status text NOT NULL DEFAULT 'queued' CHECK (status IN ('queued','running','completed','failed','cancelled','skipped','blocked')),
    summary json,
    PRIMARY KEY (job_id,name), UNIQUE (job_id,ordinal), UNIQUE (job_id,attempt_id),
    CHECK ((name IN ('control','bad'))=(parent_attempt_id IS NULL))
);
CREATE TABLE firmware_events (
    job_id text NOT NULL REFERENCES firmware_jobs(id), revision integer NOT NULL CHECK (revision>0),
    kind text NOT NULL, name text, created_at bigint NOT NULL, reason text,
    request_key text UNIQUE, request_hash text,
    PRIMARY KEY (job_id,revision),
    FOREIGN KEY (job_id,name) REFERENCES firmware_cases(job_id,name),
    CHECK ((request_key IS NULL)=(request_hash IS NULL))
);
CREATE TABLE firmware_versions (
    job_id text PRIMARY KEY REFERENCES firmware_jobs(id), id text UNIQUE NOT NULL,
    report_sha256 text NOT NULL, manifest_sha256 text NOT NULL, export_sha256 text NOT NULL,
    UNIQUE (job_id,id), UNIQUE (job_id,id,report_sha256)
);
CREATE TABLE firmware_artifacts (
    id text PRIMARY KEY, job_id text NOT NULL, version_id text NOT NULL,
    name text, path text NOT NULL, sha256 text NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
    size bigint NOT NULL CHECK (size BETWEEN 0 AND 41943040),
    UNIQUE (job_id,path),
    FOREIGN KEY (job_id,version_id) REFERENCES firmware_versions(job_id,id),
    FOREIGN KEY (job_id,name) REFERENCES firmware_cases(job_id,name),
    CHECK ((name IS NULL AND path IN ('report.json','manifest.json','export.zip'))
        OR (name IS NOT NULL AND split_part(path,'/',1)=name))
);

ALTER TABLE firmware_jobs
    ADD FOREIGN KEY (parent_job_id,parent_version_id,parent_report_sha256)
        REFERENCES firmware_versions(job_id,id,report_sha256),
    ADD FOREIGN KEY (parent_job_id,parent_attempt_id) REFERENCES firmware_cases(job_id,attempt_id);

CREATE TABLE firmware_reviews (
    id text PRIMARY KEY, job_id text NOT NULL, version_id text NOT NULL,
    revision integer NOT NULL, created_at bigint NOT NULL,
    generation text NOT NULL CHECK (generation ~ '^[0-9a-f]{32}$'),
    decision text NOT NULL CHECK (decision IN ('accept','reject','defer')),
    UNIQUE (job_id,revision),
    FOREIGN KEY (job_id,version_id) REFERENCES firmware_versions(job_id,id),
    FOREIGN KEY (job_id,revision) REFERENCES firmware_events(job_id,revision)
);

CREATE FUNCTION firmware_transition() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    j public.firmware_jobs%ROWTYPE;
BEGIN
    IF TG_TABLE_NAME='firmware_jobs' THEN
        IF TG_OP='UPDATE' THEN
            IF OLD.finished_at IS NOT NULL OR
               (current_user='vf_api' AND NOT (OLD.status IN ('queued','running') AND NEW.status='cancelling')) THEN
                RAISE EXCEPTION 'Invalid firmware job transition';
            END IF;
        ELSIF NEW.operation='validate' AND NOT EXISTS (
            SELECT FROM public.firmware_jobs a JOIN public.firmware_cases c ON c.job_id=a.id
            WHERE a.id=NEW.parent_job_id AND a.outcome='reproduced' AND a.ordinal<NEW.ordinal
              AND a.release_id=NEW.release_id AND c.name='bad' AND c.attempt_id=NEW.parent_attempt_id
        ) THEN
            RAISE EXCEPTION 'Invalid original firmware attempt';
        END IF;
        RETURN NEW;
    END IF;
    SELECT * INTO STRICT j FROM public.firmware_jobs WHERE id=NEW.job_id;
    IF TG_TABLE_NAME='firmware_events' THEN
        IF (current_user='vf_api') <> (NEW.kind IN ('approved','cancel_requested','reviewed'))
           OR (current_user='vf_api') <> (NEW.request_key IS NOT NULL)
           OR (current_user='vf_api' AND (NEW.kind='reviewed') <> (j.finished_at IS NOT NULL)) THEN
            RAISE EXCEPTION 'Invalid firmware event authority';
        END IF;
    ELSIF TG_TABLE_NAME='firmware_reviews' THEN
        IF j.operation<>'validate' OR j.finished_at IS NULL OR
           (NEW.decision='accept' AND j.outcome<>'eligible') OR NOT EXISTS (
               SELECT FROM public.firmware_events e WHERE e.job_id=j.id AND e.revision=NEW.revision
                  AND e.kind='reviewed' AND e.reason=NEW.decision AND e.created_at=NEW.created_at
           ) THEN
            RAISE EXCEPTION 'Invalid firmware review';
        END IF;
    ELSIF j.finished_at IS NOT NULL THEN
        RAISE EXCEPTION 'Firmware study is already sealed';
    ELSIF TG_TABLE_NAME='firmware_cases' THEN
        IF j.operation='reproduce' THEN
            IF NEW.name IS DISTINCT FROM (ARRAY['control','bad'])[NEW.ordinal] THEN
                RAISE EXCEPTION 'Invalid reproduction case';
            END IF;
        ELSIF NEW.name IS DISTINCT FROM (ARRAY['bad-recompile','candidate','bad-replay',
                 'candidate-recompile','candidate-replay'])[NEW.ordinal]
              OR NEW.parent_attempt_id IS DISTINCT FROM
                 (CASE WHEN NEW.ordinal<=3 THEN j.parent_attempt_id ELSE
                   (SELECT c.attempt_id FROM public.firmware_cases c WHERE c.job_id=j.id AND c.name='candidate')
                  END) THEN
            RAISE EXCEPTION 'Invalid validation case or ancestry';
        END IF;
    ELSIF j.status<>'running' OR j.lease IS NULL THEN
        RAISE EXCEPTION 'Publication requires a live job';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER firmware_authority BEFORE INSERT OR UPDATE ON firmware_jobs FOR EACH ROW EXECUTE FUNCTION firmware_transition();
CREATE TRIGGER firmware_event BEFORE INSERT ON firmware_events FOR EACH ROW EXECUTE FUNCTION firmware_transition();
CREATE TRIGGER firmware_case BEFORE INSERT OR UPDATE ON firmware_cases FOR EACH ROW EXECUTE FUNCTION firmware_transition();
CREATE TRIGGER firmware_version BEFORE INSERT ON firmware_versions FOR EACH ROW EXECUTE FUNCTION firmware_transition();
CREATE TRIGGER firmware_file BEFORE INSERT ON firmware_artifacts FOR EACH ROW EXECUTE FUNCTION firmware_transition();
CREATE TRIGGER firmware_review BEFORE INSERT ON firmware_reviews FOR EACH ROW EXECUTE FUNCTION firmware_transition();
COMMIT;

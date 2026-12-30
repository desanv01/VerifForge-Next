-- Dedicated public rehearsal only. No row here can authorize native execution.
BEGIN;
DO $$
BEGIN
    IF (SELECT version_num FROM alembic_version) IS DISTINCT FROM '15edarepairjobs'
       OR EXISTS (SELECT FROM attempts) OR EXISTS (SELECT FROM campaigns)
       OR EXISTS (SELECT FROM eda_repair_jobs) THEN
        RAISE EXCEPTION 'A new revision 15 database is required';
    END IF;
END $$;
CREATE TABLE vivado_studies (
    id text PRIMARY KEY DEFAULT gen_random_uuid()::text,
    workspace_id text UNIQUE NOT NULL CHECK (workspace_id ~ '^[0-9a-f]{32}$'),
    version integer NOT NULL DEFAULT 0 CHECK (version >= 0),
    profile text NOT NULL DEFAULT 'public-rehearsal-v1' CHECK (profile='public-rehearsal-v1')
);
CREATE UNIQUE INDEX vivado_singleton ON vivado_studies ((1));
INSERT INTO vivado_studies(workspace_id) VALUES (current_setting('vf.vivado_workspace'));

CREATE TABLE vivado_grants (
    request_key text PRIMARY KEY CHECK (request_key::uuid::text=request_key),
    workspace_id text NOT NULL REFERENCES vivado_studies(workspace_id),
    generation text NOT NULL CHECK (generation ~ '^[0-9a-f]{32}$'),
    app_head text NOT NULL CHECK (app_head ~ '^[0-9a-f]{40}$'),
    release text NOT NULL CHECK (release ~ '^sha256:[0-9a-f]{64}$'),
    stage text NOT NULL CHECK (stage IN ('original','candidate')),
    expires_at timestamptz NOT NULL,
    UNIQUE(request_key,workspace_id,generation,stage)
);
CREATE TABLE vivado_attempts (
    id text PRIMARY KEY CHECK (id::uuid::text=id),
    study_id text NOT NULL REFERENCES vivado_studies(id),
    stage text NOT NULL, parent_id text REFERENCES vivado_attempts(id),
    request_key text NOT NULL UNIQUE, workspace_id text NOT NULL, generation text NOT NULL,
    FOREIGN KEY(request_key,workspace_id,generation,stage)
        REFERENCES vivado_grants(request_key,workspace_id,generation,stage),
    status text NOT NULL DEFAULT 'queued' CHECK (status IN
        ('queued','running','cancelling','completed','cancelled','held')),
    job_id text UNIQUE, lease text UNIQUE,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    started_at timestamptz, heartbeat_at timestamptz, finished_at timestamptz,
    CHECK ((parent_id IS NULL)=(stage='original')),
    CHECK ((lease IS NULL)=(started_at IS NULL) AND (lease IS NULL)=(heartbeat_at IS NULL)),
    CHECK ((finished_at IS NOT NULL)=(status IN ('completed','cancelled','held'))),
    CHECK (status NOT IN ('running','cancelling','completed') OR (lease IS NOT NULL AND job_id IS NOT NULL))
);
CREATE UNIQUE INDEX vivado_active ON vivado_attempts(study_id)
    WHERE status IN ('queued','running','cancelling','held');
CREATE UNIQUE INDEX vivado_publication ON vivado_attempts(study_id,stage) WHERE status='completed';
CREATE TABLE vivado_events (
    seq integer PRIMARY KEY CHECK (seq>0),
    attempt_id text NOT NULL REFERENCES vivado_attempts(id),
    action text NOT NULL CHECK (action IN ('approve','reserve','running','simulated','completed',
        'cancelling','cancelled','held','verify','decision')),
    actor text NOT NULL DEFAULT current_user,
    at timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE(seq,attempt_id,action)
);
CREATE TABLE vivado_requests (
    request_key text PRIMARY KEY CHECK (request_key::uuid::text=request_key),
    version integer NOT NULL, attempt_id text NOT NULL,
    action text NOT NULL, request_sha256 text NOT NULL CHECK (request_sha256 ~ '^[0-9a-f]{64}$'),
    FOREIGN KEY(version,attempt_id,action) REFERENCES vivado_events(seq,attempt_id,action)
);
CREATE TABLE vivado_decisions (
    attempt_id text PRIMARY KEY REFERENCES vivado_attempts(id),
    outcome text NOT NULL CHECK (outcome IN ('accept','reject','inconclusive')),
    reason text NOT NULL CHECK (length(reason) BETWEEN 1 AND 500)
);
-- Small public fixtures only. Atomic SQL publication avoids an external staging tree.
CREATE TABLE vivado_files (
    id text PRIMARY KEY DEFAULT gen_random_uuid()::text,
    attempt_id text NOT NULL REFERENCES vivado_attempts(id),
    publication integer NOT NULL CHECK (publication IN (1,2)),
    name text NOT NULL CHECK (name ~ '^[A-Za-z0-9][A-Za-z0-9_.-]{0,119}$'),
    size integer NOT NULL CHECK (size BETWEEN 1 AND 16777216),
    sha256 text NOT NULL, body bytea NOT NULL,
    CHECK (size=octet_length(body) AND sha256=encode(sha256(body),'hex')),
    CHECK (publication=1 OR name IN ('report.json','rehearsal.zip')),
    UNIQUE(attempt_id,publication,name)
);
CREATE FUNCTION vivado_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_TABLE_NAME='vivado_attempts' THEN
        IF TG_OP='INSERT' THEN
            IF NEW.status<>'queued' OR NEW.job_id IS NOT NULL OR NEW.lease IS NOT NULL
                OR NEW.parent_id IS NOT NULL AND NOT EXISTS (
                    SELECT FROM public.vivado_attempts WHERE id=NEW.parent_id
                        AND stage='original' AND status='completed') THEN
                RAISE EXCEPTION 'Invalid rehearsal intent';
            END IF;
        ELSIF OLD.status IN ('completed','cancelled','held')
            OR OLD.job_id IS NOT NULL AND NEW.job_id IS DISTINCT FROM OLD.job_id
            OR OLD.lease IS NOT NULL AND NEW.lease IS DISTINCT FROM OLD.lease
            OR current_user='vf_api' AND NOT (
                OLD.status='queued' AND NEW.status='cancelled'
                OR OLD.status='running' AND NEW.status='cancelling')
            OR current_user='vf_worker' AND NOT (
                OLD.status='queued' AND NEW.status IN ('queued','running','held')
                OR OLD.status='running' AND NEW.status IN ('running','completed','held')
                OR OLD.status='cancelling' AND NEW.status IN ('cancelled','held')
                OR OLD.status='cancelling' AND NEW.status='cancelling'
                    AND (to_jsonb(OLD)-'heartbeat_at')=(to_jsonb(NEW)-'heartbeat_at')) THEN
            RAISE EXCEPTION 'Invalid rehearsal transition';
        END IF;
    ELSIF TG_TABLE_NAME='vivado_events' THEN
        IF NEW.seq<>(SELECT version FROM public.vivado_studies)
            OR current_user='vf_worker' AND NEW.action NOT IN
                ('reserve','running','simulated','completed','cancelled','held')
            OR current_user='vf_api' AND NEW.action NOT IN
                ('approve','cancelling','cancelled','verify','decision') THEN
            RAISE EXCEPTION 'Invalid rehearsal event';
        END IF;
    ELSIF TG_TABLE_NAME='vivado_files' THEN
        IF current_user='vf_worker' AND (NEW.publication<>1 OR NOT EXISTS (
                SELECT FROM public.vivado_attempts WHERE id=NEW.attempt_id AND status='running'))
            OR current_user='vf_api' AND (NEW.publication<>2 OR NOT EXISTS (
                SELECT FROM public.vivado_decisions WHERE attempt_id=NEW.attempt_id)) THEN
            RAISE EXCEPTION 'Invalid rehearsal publication';
        END IF;
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER vivado_transition BEFORE UPDATE OR INSERT ON vivado_attempts
    FOR EACH ROW EXECUTE FUNCTION vivado_guard();
CREATE TRIGGER vivado_event BEFORE INSERT ON vivado_events
    FOR EACH ROW EXECUTE FUNCTION vivado_guard();
CREATE TRIGGER vivado_member BEFORE INSERT ON vivado_files
    FOR EACH ROW EXECUTE FUNCTION vivado_guard();
COMMIT;

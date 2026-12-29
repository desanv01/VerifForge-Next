-- Only on a new dedicated database. The ordinary revision and catalog are untouched.
BEGIN;
DO $$
BEGIN
    IF (SELECT version_num FROM alembic_version) IS DISTINCT FROM '15edarepairjobs'
       OR EXISTS (SELECT FROM campaigns) OR EXISTS (SELECT FROM attempts)
       OR EXISTS (SELECT FROM evidence_exports) OR EXISTS (SELECT FROM findings) THEN
        RAISE EXCEPTION 'Recovery needs a fresh revision 15 study database';
    END IF;
END $$;
CREATE TABLE recovery_cases (
    id text PRIMARY KEY DEFAULT gen_random_uuid()::text,
    workspace_id text NOT NULL CHECK (workspace_id ~ '^[0-9a-f]{32}$'),
    mode text NOT NULL CHECK (mode IN ('control','drill')),
    version integer NOT NULL DEFAULT 0 CHECK (version >= 0),
    state text NOT NULL DEFAULT 'fresh' CHECK (state IN (
        'fresh','held','armed','signaling','interrupted','fenced','reconciled',
        'authorized','replacement','control','cancelled','hold','sealed')),
    generation text CHECK (generation ~ '^[0-9a-f]{32}$'),
    original_id varchar(36) REFERENCES attempts(id),
    replacement_id varchar(36) REFERENCES attempts(id),
    recovery_of varchar(36) UNIQUE REFERENCES attempts(id),
    export_id varchar(36) REFERENCES evidence_exports(id),
    delivery json, export_delivery json, expires_at bigint,
    receipt_sha256 text CHECK (receipt_sha256 ~ '^[0-9a-f]{64}$'),
    CHECK ((state='fresh')=(original_id IS NULL) AND (state='fresh')=(generation IS NULL)),
    CHECK ((replacement_id IS NULL)=(recovery_of IS NULL)),
    CHECK (replacement_id IS NULL OR
           (mode='drill' AND recovery_of=original_id AND replacement_id<>original_id)),
    CHECK (export_id IS NULL OR replacement_id IS NOT NULL),
    CHECK (mode='drill' OR state IN ('fresh','control','cancelled','hold','sealed')),
    CHECK (mode='control' OR state<>'control')
);
CREATE UNIQUE INDEX recovery_one_case ON recovery_cases ((1));
INSERT INTO recovery_cases(workspace_id,mode)
    VALUES(current_setting('vf.recovery_workspace'),current_setting('vf.recovery_mode'));

CREATE TABLE recovery_events (
    case_id text NOT NULL REFERENCES recovery_cases(id),
    version integer NOT NULL CHECK (version>0),
    generation text NOT NULL CHECK (generation ~ '^[0-9a-f]{32}$'),
    action text NOT NULL,
    actor text NOT NULL CHECK (actor IN ('api','worker','host')),
    request_key text UNIQUE,
    request_sha256 text NOT NULL CHECK (request_sha256 ~ '^[0-9a-f]{64}$'),
    payload json NOT NULL, created_at timestamptz NOT NULL,
    PRIMARY KEY(case_id,version), UNIQUE(case_id,generation,action),
    CHECK ((actor='api')=(request_key IS NOT NULL))
);
CREATE UNIQUE INDEX recovery_one_decision ON recovery_events(case_id, action)
    WHERE actor<>'worker';
CREATE UNIQUE INDEX recovery_one_publication ON run_events(campaign_id,kind)
    WHERE kind IN ('fifo.published','attempt.interrupted','fifo.admitted','fifo.export.requested');

-- Neither application role can author a host decision, reopen a spent grant,
-- modify a receipt or fabricate an earlier generation.
CREATE FUNCTION recovery_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_TABLE_NAME='recovery_events' THEN
        IF (current_user='vf_api') <> (NEW.actor='api')
           OR (current_user='vf_worker') <> (NEW.actor='worker')
           OR NEW.actor='api' AND NEW.action NOT IN ('submit','cancel','replacement','export')
           OR NEW.actor='worker' AND NEW.action NOT IN
              ('reserve_attempt','ack_attempt','checkpoint','hold','reserve_export','ack_export')
           OR NOT EXISTS (SELECT FROM public.recovery_cases c WHERE c.id=NEW.case_id
                          AND c.version=NEW.version AND c.generation=NEW.generation) THEN
            RAISE EXCEPTION 'Invalid recovery event';
        END IF;
    ELSE
        IF NEW.version<>OLD.version+1 OR OLD.state IN ('hold','sealed','cancelled')
           OR (current_user='vf_worker' AND
               (OLD.state NOT IN ('control','armed','replacement') OR NEW.state NOT IN (OLD.state,'hold')))
           OR (current_user='vf_api' AND NOT (
               (OLD.state='fresh' AND NEW.state IN ('held','control') AND NEW.replacement_id IS NULL)
               OR (NEW.generation=OLD.generation AND NEW.original_id=OLD.original_id AND (
                   (OLD.state='authorized' AND NEW.state='replacement' AND NEW.replacement_id IS NOT NULL
                       AND NEW.expires_at=OLD.expires_at AND NEW.export_id IS NULL)
                   OR (OLD.state='replacement' AND NEW.state='replacement' AND OLD.export_id IS NULL
                       AND NEW.export_id IS NOT NULL AND NEW.replacement_id=OLD.replacement_id
                       AND NEW.expires_at=OLD.expires_at)
                   OR (OLD.state IN ('held','armed','control','replacement') AND NEW.state='cancelled'
                       AND NEW.replacement_id IS NOT DISTINCT FROM OLD.replacement_id
                       AND NEW.export_id IS NULL))))) THEN
            RAISE EXCEPTION 'Invalid recovery transition';
        END IF;
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER recovery_authority BEFORE UPDATE ON recovery_cases
    FOR EACH ROW EXECUTE FUNCTION recovery_guard();
CREATE TRIGGER recovery_event BEFORE INSERT ON recovery_events
    FOR EACH ROW EXECUTE FUNCTION recovery_guard();
COMMIT;

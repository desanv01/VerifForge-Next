-- Install once after Alembic 15 in a new Guided database. No legacy metadata changes.
BEGIN;
DO $$
BEGIN
    IF (SELECT version_num FROM alembic_version) IS DISTINCT FROM '15edarepairjobs' THEN
        RAISE EXCEPTION 'Guided requires schema 15';
    END IF;
END $$;
CREATE TABLE guided_slot (
    id integer PRIMARY KEY CHECK (id = 1),
    version integer NOT NULL CHECK (version = 1),
    mode text NOT NULL CHECK (mode IN ('live','rehearsal')),
    UNIQUE (id, mode)
);
INSERT INTO guided_slot VALUES (1, 1, current_setting('vf.guided_mode'));

CREATE TABLE guided_investigations (
    id text PRIMARY KEY,
    project_id text NOT NULL REFERENCES projects(id) CHECK (project_id IN ('fifo_correct','fifo_reset_bug')),
    question text NOT NULL CHECK (length(question) BETWEEN 1 AND 240),
    workspace_id text NOT NULL, generation text NOT NULL, release_id text NOT NULL,
    app_release text NOT NULL CHECK (app_release ~ '^[a-f0-9]{40}$'),
    slot integer NOT NULL DEFAULT 1, mode text NOT NULL,
    created_at bigint NOT NULL, expires_at bigint NOT NULL CHECK (expires_at > created_at AND expires_at <= created_at + 1800),
    FOREIGN KEY (slot,mode) REFERENCES guided_slot(id,mode)
);
CREATE TABLE guided_calls (
    id text PRIMARY KEY,
    investigation_id text NOT NULL REFERENCES guided_investigations(id),
    round integer NOT NULL CHECK (round IN (1,2)),
    state text NOT NULL DEFAULT 'pending' CHECK (state IN
        ('pending','claimed','invoked','cancelled','expired','unknown','rejected','accepted','stop','repeated')),
    generation text NOT NULL, sha256 text NOT NULL,
    preview jsonb NOT NULL CHECK (octet_length(preview->>'payload') <= 7168),
    feedback_id text, feedback_sha256 text,
    created_at bigint NOT NULL, expires_at bigint NOT NULL CHECK (expires_at > created_at AND expires_at <= created_at + 300),
    owner_hash text, invoked_at bigint, invocation integer UNIQUE CHECK (invocation IN (1,2)),
    receipt jsonb, reason text, usage jsonb, identity jsonb, response_sha256 text,
    CHECK ((round = 1 AND feedback_id IS NULL AND feedback_sha256 IS NULL) OR
           (round = 2 AND feedback_id IS NOT NULL AND feedback_sha256 IS NOT NULL)),
    CHECK ((invocation IS NULL) = (invoked_at IS NULL)),
    CHECK (invoked_at IS NULL OR (invoked_at >= created_at AND invoked_at < expires_at)),
    CHECK ((invocation IS NULL) = (state IN ('pending','claimed','cancelled','expired'))),
    UNIQUE (investigation_id,round), UNIQUE (id,investigation_id,round)
);
CREATE UNIQUE INDEX guided_one_active ON guided_calls ((1)) WHERE state IN ('pending','claimed','invoked','unknown');
CREATE TABLE guided_proposals (
    id text PRIMARY KEY,
    investigation_id text NOT NULL REFERENCES guided_investigations(id),
    round integer NOT NULL CHECK (round IN (1,2)),
    origin text NOT NULL CHECK (origin IN ('manual','model','edited')),
    call_id text, parent_id text, created_at bigint NOT NULL,
    seed bigint NOT NULL CHECK (seed BETWEEN 0 AND 4294967295),
    operations jsonb NOT NULL CHECK (jsonb_array_length(operations) BETWEEN 4 AND 12),
    occupancy jsonb NOT NULL, plan_sha256 text NOT NULL, stimulus_sha256 text NOT NULL,
    UNIQUE (id,investigation_id,round),
    FOREIGN KEY (call_id,investigation_id,round) REFERENCES guided_calls(id,investigation_id,round),
    FOREIGN KEY (parent_id,investigation_id,round) REFERENCES guided_proposals(id,investigation_id,round),
    CHECK ((origin='model' AND call_id IS NOT NULL AND parent_id IS NULL) OR
           (origin='manual' AND round=1 AND call_id IS NULL AND parent_id IS NULL) OR
           (origin='edited' AND round=1 AND parent_id IS NOT NULL))
);
CREATE UNIQUE INDEX guided_one_reply ON guided_proposals (call_id) WHERE origin='model';
CREATE TABLE guided_runs (
    id text PRIMARY KEY, investigation_id text NOT NULL, proposal_id text NOT NULL,
    round integer NOT NULL DEFAULT 1 CHECK (round=1),
    kind text NOT NULL CHECK (kind IN ('original','replay')),
    campaign_id text NOT NULL UNIQUE, attempt_id text NOT NULL UNIQUE, created_at bigint NOT NULL,
    FOREIGN KEY (proposal_id,investigation_id,round) REFERENCES guided_proposals(id,investigation_id,round),
    FOREIGN KEY (attempt_id,campaign_id) REFERENCES attempts(id,campaign_id),
    UNIQUE (investigation_id,kind), UNIQUE (attempt_id,investigation_id,kind)
);
CREATE TABLE guided_feedback (
    id text PRIMARY KEY, investigation_id text NOT NULL UNIQUE,
    attempt_id text NOT NULL UNIQUE, created_at bigint NOT NULL,
    kind text NOT NULL DEFAULT 'original' CHECK (kind='original'),
    data jsonb NOT NULL, proof jsonb NOT NULL, sha256 text NOT NULL,
    FOREIGN KEY (attempt_id,investigation_id,kind) REFERENCES guided_runs(attempt_id,investigation_id,kind),
    UNIQUE (id,investigation_id,sha256)
);
ALTER TABLE guided_calls ADD FOREIGN KEY (feedback_id,investigation_id,feedback_sha256)
    REFERENCES guided_feedback(id,investigation_id,sha256);

CREATE TABLE guided_events (
    id text PRIMARY KEY, investigation_id text NOT NULL REFERENCES guided_investigations(id),
    revision integer NOT NULL CHECK (revision>0), kind text NOT NULL, object_id text NOT NULL,
    created_at bigint NOT NULL, request_key text UNIQUE, request_hash text,
    UNIQUE (investigation_id,revision)
);

-- No API or History principal may forge provider ownership, publication or receipts.
CREATE FUNCTION guided_deadline() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    t bigint := floor(extract(epoch FROM clock_timestamp()));
BEGIN
    IF NEW.created_at > t OR NEW.expires_at <= t THEN
        RAISE EXCEPTION 'Invalid Guided approval window';
    END IF;
    IF TG_TABLE_NAME = 'guided_calls' THEN
        IF NOT EXISTS (
            SELECT FROM public.guided_investigations i
            WHERE i.id=NEW.investigation_id AND i.project_id='fifo_reset_bug'
                AND i.created_at <= NEW.created_at AND NEW.expires_at <= i.expires_at
        ) THEN RAISE EXCEPTION 'Grant outside investigation window'; END IF;
        IF NEW.invoked_at > t THEN RAISE EXCEPTION 'Invalid invocation time'; END IF;
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER guided_investigation_time BEFORE INSERT ON guided_investigations
    FOR EACH ROW EXECUTE FUNCTION guided_deadline();
CREATE TRIGGER guided_call_time BEFORE INSERT ON guided_calls
    FOR EACH ROW EXECUTE FUNCTION guided_deadline();
CREATE TRIGGER guided_invocation_time BEFORE UPDATE ON guided_calls
    FOR EACH ROW WHEN (NEW.state IN ('claimed','invoked')) EXECUTE FUNCTION guided_deadline();

CREATE FUNCTION guided_transition() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_TABLE_NAME = 'guided_proposals' THEN
        IF (NEW.origin = 'model') <> (current_user = 'vf_guided') THEN
            RAISE EXCEPTION 'Wrong proposal authority';
        END IF;
    ELSIF current_user = 'vf_api' AND NOT (
        (OLD.state IN ('pending','claimed') AND NEW.state IN ('cancelled','expired')) OR
        (OLD.state = 'invoked' AND NEW.state = 'unknown')
    ) THEN
        RAISE EXCEPTION 'Wrong call authority';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER guided_authority BEFORE UPDATE ON guided_calls
    FOR EACH ROW EXECUTE FUNCTION guided_transition();
CREATE TRIGGER guided_origin BEFORE INSERT ON guided_proposals
    FOR EACH ROW EXECUTE FUNCTION guided_transition();

-- The API can enqueue and cancel. Publication remains a worker-only operation.
-- service.lock performs a no-op UPDATE on campaigns, including terminal campaigns.
CREATE FUNCTION guided_engineering_write() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF current_user <> 'vf_api' THEN RETURN NEW; END IF;
    IF TG_TABLE_NAME = 'campaigns' THEN
        IF TG_OP = 'UPDATE' AND NEW.execution_status = OLD.execution_status THEN RETURN NEW; END IF;
        IF NEW.verdict IS NOT NULL OR NOT (
            (TG_OP = 'INSERT' AND NEW.execution_status = 'draft') OR
            (TG_OP = 'UPDATE' AND OLD.execution_status = 'draft' AND NEW.execution_status = 'queued') OR
            (TG_OP = 'UPDATE' AND OLD.execution_status IN ('queued','running') AND NEW.execution_status = 'cancelled')
        ) THEN RAISE EXCEPTION 'Invalid campaign transition'; END IF;
    ELSIF TG_TABLE_NAME = 'attempts' THEN
        IF NEW.verdict IS NOT NULL OR coalesce(NEW.result::text,'null') <> 'null' OR NOT (
            (TG_OP = 'INSERT' AND NEW.execution_status = 'queued') OR
            (TG_OP = 'UPDATE' AND OLD.execution_status IN ('queued','running') AND NEW.execution_status = 'cancelled')
        ) THEN RAISE EXCEPTION 'Invalid attempt transition'; END IF;
    ELSIF TG_TABLE_NAME = 'evidence_exports' THEN
        IF NEW.sha256 IS NOT NULL OR NEW.size_bytes IS NOT NULL OR NOT (
            (TG_OP = 'INSERT' AND NEW.status = 'queued') OR
            (TG_OP = 'UPDATE' AND OLD.status IN ('queued','running') AND NEW.status = 'cancelled')
        ) THEN RAISE EXCEPTION 'Invalid export transition'; END IF;
    ELSIF TG_TABLE_NAME = 'run_events' THEN
        IF NEW.kind NOT IN ('campaign.created','campaign.replay_requested','attempt.queued',
            'fifo.draft','fifo.admitted','guided.approved','campaign.cancelled','fifo.export.requested')
        THEN RAISE EXCEPTION 'Invalid event authority'; END IF;
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER guided_campaign BEFORE INSERT OR UPDATE ON campaigns
    FOR EACH ROW EXECUTE FUNCTION guided_engineering_write();
CREATE TRIGGER guided_attempt BEFORE INSERT OR UPDATE ON attempts
    FOR EACH ROW EXECUTE FUNCTION guided_engineering_write();
CREATE TRIGGER guided_export BEFORE INSERT OR UPDATE ON evidence_exports
    FOR EACH ROW EXECUTE FUNCTION guided_engineering_write();
CREATE TRIGGER guided_event BEFORE INSERT ON run_events
    FOR EACH ROW EXECUTE FUNCTION guided_engineering_write();

-- FIFO admission creates the attempt before its Guided link. Both must commit together.
CREATE FUNCTION guided_linked_attempt() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF current_user = 'vf_api' AND NOT EXISTS (
        SELECT FROM public.guided_runs r JOIN public.guided_proposals p ON p.id=r.proposal_id
            JOIN public.guided_investigations i ON i.id=r.investigation_id
            JOIN public.campaigns c ON c.id=r.campaign_id
        WHERE r.attempt_id=NEW.id AND r.campaign_id=NEW.campaign_id
            AND p.round=1 AND c.project_id=i.project_id
            AND c.plan->>'experiment_id'='guided-' || p.id
            AND (c.plan->'operations')::jsonb=p.operations
            AND (c.plan->>'seed')::bigint=p.seed
    ) THEN RAISE EXCEPTION 'Missing reviewed first-round selection'; END IF;
    RETURN NEW;
END $$;
CREATE CONSTRAINT TRIGGER guided_link AFTER INSERT ON attempts DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW EXECUTE FUNCTION guided_linked_attempt();
COMMIT;

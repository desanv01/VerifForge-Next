#!/usr/bin/env bash
# One uninterrupted, disposable Linux control. No interruption or recovery approval.
set -euo pipefail
test "$(id -u)" != 0
test "$GITHUB_ACTIONS" = true
work=$(mktemp -d)
prefix="recovery-$GITHUB_RUN_ID-$GITHUB_RUN_ATTEMPT"
ci="$GITHUB_WORKSPACE/scripts/ci_recovery.py"
head=$(git rev-parse HEAD)
owned=()
settle() {
  local i id
  if [[ -n "${database:-}" ]]; then
    docker logs "$database" 2>&1 | sed -nE 's/^.*ERROR:  (permission denied for (table|relation|sequence) [a-z_]+|Invalid recovery (transition|event)).*$/PostgreSQL: \1/p' || true
  fi
  for ((i=${#owned[@]}-1; i>=0; i--)); do
    id=${owned[i]}
    docker stop --time -1 "$id" >/dev/null
    docker rm "$id" >/dev/null
  done
}
trap settle EXIT
start_role() {
  id=$(docker run -d "$@")
  owned+=("$id")
}
mkdir -p "$work"/{build,control,artifacts,socket,rpc,broker}
git archive HEAD src targets migrations pyproject.toml uv.lock alembic.ini infra/app infra/rtl | tar -xC "$work/build"
cd "$work/build"
mkdir -p web/assets
printf '<html><head></head><body></body></html>' >web/index.html
printf '{}' >pins.json
docker build -f infra/app/Dockerfile.daily-base -t "$prefix-base" .
docker build --network none --build-arg "BASE=$prefix-base" -f infra/app/Dockerfile.daily -t "$prefix-app" .
docker build -f infra/rtl/Dockerfile -t "$prefix-tools" .
docker build --network none --build-arg "BASE=$prefix-tools" -f infra/app/Dockerfile.execution -t "$prefix-sim" .
release=$(docker image inspect "$prefix-sim" --format '{{.Id}}')
docker pull postgres:16-alpine
docker pull valkey/valkey:8.1.4-alpine
locked=(--network none --pull never --read-only --cap-drop ALL --security-opt no-new-privileges --pids-limit 128 --cpus 2)
small=("${locked[@]}" --memory 640m --tmpfs /tmp:rw,nosuid,nodev,noexec,size=64m)
chmod 750 "$work/socket" "$work/rpc" "$work/broker"
chmod 755 "$work/artifacts" "$work/control"
docker run --rm --network none --read-only --cap-drop ALL --cap-add CHOWN \
  -v "$work/socket:/socket" -v "$work/rpc:/rpc" -v "$work/broker:/broker" -v "$work/artifacts:/artifacts" \
  --entrypoint sh postgres:16-alpine -ec 'chown 70:70 /socket; chown 1000:1000 /rpc /broker; chown 1:1 /artifacts'
start_role "${small[@]}" --user 70:70 -v "$work/socket:/socket" -v "$PWD/infra/app/recovery:/policy:ro" \
  --tmpfs /var/lib/postgresql/data:rw,uid=70,gid=70,mode=0700,size=256m \
  --entrypoint sh postgres:16-alpine -ec 'initdb -D "$PGDATA" --auth-local peer --auth-host reject --locale=C -E UTF8 >/dev/null
    exec postgres -c listen_addresses= -c unix_socket_directories=/socket -c hba_file=/policy/hba -c ident_file=/policy/ident'
database=$id
db() { docker exec -i --user 70:70 "$database" psql -XqAt -v ON_ERROR_STOP=1 -h /socket -U postgres -d "$1"; }
url() { echo "VERIFORGE_DATABASE_URL=postgresql+psycopg://$1@/veriforge?host=/socket"; }
admin() {
  docker run --rm -i "${small[@]}" --user 70:70 -v "$work/socket:/socket:ro" -v "$work/artifacts:/artifacts:ro" \
    -e VERIFORGE_ARTIFACT_ROOT=/artifacts -e VF_FIFO_RELEASE="$release" -e "$(url postgres)" "$prefix-app" "$@"
}
for i in {1..30}; do
  if docker exec --user 70:70 "$database" pg_isready -h /socket -U postgres; then break; fi
  sleep 1
done
echo 'CREATE DATABASE veriforge' | db postgres
admin alembic upgrade head
owner=$(python3 "$ci" launch "$work/control" "$head")
{ echo "SET vf.recovery_workspace='$owner'; SET vf.recovery_mode='control';"; cat infra/app/recovery/schema-v1.sql; } | db veriforge
admin python -c 'from veriforge.core import database, catalog
with database.session_factory(database.make_engine()).begin() as s: catalog.seed_catalog(s)'
db veriforge <infra/app/recovery/roles.sql
# Exercise the installed controller's exact ACL comparison on a real fresh
# database before either writer can log in. Include a column-level denial.
python3 -B - "$GITHUB_WORKSPACE/scripts" "$database" "$owner" <<'PY'
import hashlib, subprocess, sys
from pathlib import Path
from types import SimpleNamespace
sys.path.insert(0, sys.argv[1])
from daily.support import Hold
from execution.recovery_custody import verify_identity
policy = Path("infra/app/recovery")
def sql(statement):
    return subprocess.check_output(["docker", "exec", "-i", "--user", "70:70", sys.argv[2],
        "psql", "-XqAt", "-v", "ON_ERROR_STOP=1", "-h", "/socket", "-U", "postgres", "-d", "veriforge"],
        text=True, input=statement, timeout=20)
def verify(query):
    verify_identity(SimpleNamespace(sql=query, policy=policy,
        release={"policy": {"roles.sql": hashlib.sha256((policy / "roles.sql").read_bytes()).hexdigest()}},
        state=dict(services={"db": {}}, source_workspace=sys.argv[3], mode="control", snapshot=None)))
verify(sql)
try:
    verify(lambda query: sql("BEGIN; GRANT UPDATE (version) ON recovery_cases TO vf_history; " + query + "; ROLLBACK;"))
except Hold:
    pass
else:
    raise AssertionError("Unexpected column authority accepted")
verify(sql)
PY
# Verify rollback and actual role denials, without committing an admission.
db veriforge <<'SQL'
BEGIN;
UPDATE recovery_cases SET version=version+1;
ROLLBACK;
ALTER ROLE vf_api LOGIN;
ALTER ROLE vf_worker LOGIN;
SET ROLE vf_api;
DO $$ BEGIN
    UPDATE attempts SET result='{}';
    RAISE EXCEPTION 'Unexpected publication rights';
EXCEPTION WHEN insufficient_privilege THEN NULL; END $$;
-- The ORM must flush all fields and the incremented version together.
DO $$ BEGIN
    UPDATE recovery_cases SET generation=repeat('a',32);
    RAISE EXCEPTION 'Unexpected partial admission';
EXCEPTION WHEN raise_exception THEN
    IF SQLERRM <> 'Invalid recovery transition' THEN RAISE; END IF;
END $$;
RESET ROLE;
SET ROLE vf_worker;
DO $$ BEGIN
    UPDATE recovery_cases SET receipt_sha256=repeat('a',64);
    RAISE EXCEPTION 'Unexpected decision rights';
EXCEPTION WHEN insufficient_privilege THEN NULL; END $$;
RESET ROLE;
SQL
test "$(db veriforge <<'SQL'
SELECT current_setting('server_version_num')::int / 10000,
       (SELECT version_num FROM alembic_version),
       (SELECT count(*) FROM pg_tables WHERE schemaname='public'),
       (SELECT count(*) FROM attempts), (SELECT count(*) FROM recovery_events),
       has_table_privilege('vf_history','recovery_events','INSERT'), mode,state,version FROM recovery_cases;
SQL
)" = '16|15edarepairjobs|29|0|0|f|control|fresh|0'
start_role "${small[@]}" --user 1000:1000 -v "$work/broker:/broker" \
  --tmpfs /data:rw,noexec,nosuid,nodev,size=16m --entrypoint valkey-server valkey/valkey:8.1.4-alpine \
  --port 0 --unixsocket /broker/valkey --unixsocketperm 770 --save '' --appendonly no --maxmemory 64mb --maxmemory-policy noeviction
broker=$id
kv() { docker exec "$broker" valkey-cli --raw -s /broker/valkey "$@"; }
start_role "${locked[@]}" --memory 2g --tmpfs /tmp:rw,exec,nosuid,nodev,size=512m \
  -v "$work/rpc:/rpc" -e VF_FIFO_RELEASE="$release" "$release"
sim=$id
for i in {1..30}; do
  if docker exec "$broker" test -S /broker/valkey; then break; fi
  sleep 1
done
test "$(kv DBSIZE)" = 0
common=(--group-add 70 -v "$work/socket:/socket:ro" -v "$work/control:/control:ro" -e VERIFORGE_ARTIFACT_ROOT=/artifacts
        -e VF_SESSION_SHA256="$(sha256sum "$work/control/session.json" | cut -d' ' -f1)" -e VF_FIFO_RELEASE="$release")
start_role "${small[@]}" "${common[@]}" --user 1:1 --group-add 1000 \
  -v "$work/artifacts:/artifacts" -v "$work/broker:/broker:ro" -v "$work/rpc:/rpc:ro" -e "$(url vf_worker)" \
  "$prefix-app" python -m veriforge.core.recovery_runtime
worker=$id
start_role "${small[@]}" "${common[@]}" --user 2:2 \
  -v "$work/artifacts:/artifacts:ro" -e "$(url vf_api)" "$prefix-app" python -m veriforge.api.recovery_workbench
api=$id
client() { docker exec -i --user 4:70 "$api" python -B - "$@" <"$ci"; }
client deny
python3 "$ci" observe "$work/control" "$database" "$broker" "$sim" "$worker" "$api"
# Exercise the same permissions in a rollback-only transaction first. If
# PostgreSQL refuses it, expose only the SQLSTATE and code locations.
docker exec -i --user 2:2 "$api" python -B - <<'PY'
from uuid import uuid4
import traceback
from veriforge.core import database, recovery_runtime, recovery_store as store
try:
    launch = recovery_runtime.current()
    with database.session_factory(database.make_engine())() as s:
        case = store.lock_case(s, launch)
        body = dict(workspace_id=launch['workspace_id'], generation=launch['generation'], version=0)
        store.apply_request(s, case, launch, 'submit', str(uuid4()), body, root='/artifacts', ready=lambda _: None)
        assert case.version == 1 and case.state == 'control'
        s.rollback()
except Exception as exc:
    print(type(exc).__name__, getattr(getattr(exc, 'orig', None), 'sqlstate', None))
    print([(frame.name, frame.lineno) for frame in traceback.extract_tb(exc.__traceback__) if '/veriforge/' in frame.filename])
    raise SystemExit(1) from None
PY
client run
# Match the one approved RQ job to its SQL claim, without reading the broker body.
job=$(echo "SELECT delivery->>'job_id' FROM recovery_cases" | db veriforge)
name=$(echo "SELECT 'vf-recovery-'||generation FROM recovery_cases" | db veriforge)
for i in {1..20}; do
  if test "$(kv HGET "rq:job:$job" status)" = finished; then break; fi
  sleep 1
done
test "$(kv HGET "rq:job:$job" status)" = finished
test "$(kv HGET "rq:job:$job" worker_name)" = "$name"
test "$(kv HGET "rq:job:$job" origin)" = vf-live-fifo
test "$(kv ZRANGE rq:finished:vf-live-fifo 0 -1)" = "$job"
test "$(kv LLEN rq:queue:vf-live-fifo)" = 0
test "$(kv ZCARD rq:wip:vf-live-fifo)" = 0
test "$(kv ZCARD rq:failed:vf-live-fifo)" = 0
test "$(db veriforge <<'SQL'
BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
SELECT (SELECT count(*) FROM campaigns), (SELECT count(*) FROM experiments),
       (SELECT count(*) FROM attempt_experiments), (SELECT count(*) FROM attempts),
       (SELECT count(*) FROM dispatches WHERE sent_at IS NOT NULL AND error IS NULL),
       (SELECT count(*) FROM findings WHERE attempt_id=a.id),
       (SELECT count(*) FROM replay_links), (SELECT count(*) FROM evidence_exports),
       (SELECT string_agg(actor||'.'||action,',' ORDER BY version) FROM recovery_events),
       (SELECT string_agg(kind,',' ORDER BY sequence) FROM run_events),
       a.execution_status, a.verdict, json_array_length(a.result->'trace'),
       a.result->'failure_signature'->>'first_cycle', c.delivery->>'acknowledged',
       c.delivery->>'lease_sha256'=encode(sha256(convert_to(a.lease,'UTF8')),'hex')
  FROM recovery_cases c JOIN attempts a ON a.id=c.original_id AND a.id=c.delivery->>'ident'
  JOIN recovery_events s ON s.case_id=c.id AND s.version=1 AND s.generation=c.generation
  JOIN recovery_events r ON r.case_id=c.id AND r.version=2 AND r.generation=c.generation
  JOIN recovery_events k ON k.case_id=c.id AND k.version=3 AND k.generation=c.generation
 WHERE c.state='control' AND c.version=3 AND c.delivery->>'role'='C' AND c.delivery->>'worker'='vf-recovery-'||c.generation
   AND c.delivery->>'case_id'=c.id AND c.delivery->>'kind'='attempt' AND c.delivery->>'version'='2'
   AND s.payload->>'attempt_id'=a.id AND k.payload::jsonb=c.delivery::jsonb
   AND r.payload::jsonb=(k.payload::jsonb || '{"acknowledged":false}'::jsonb);
COMMIT;
SQL
)" = '1|1|1|1|1|1|0|0|api.submit,worker.reserve_attempt,worker.ack_attempt|campaign.created,fifo.draft,attempt.queued,fifo.admitted,attempt.running,attempt.checking,attempt.completed,fifo.published|completed|design_mismatch|18|14|true|t'
echo "SELECT json_build_object('workspace_id',workspace_id,'case_id',id,'generation',generation,'version',version,
  'expires_at',floor(extract(epoch FROM now()))::bigint+240,
  'receipt_sha256',encode(sha256(convert_to(delivery::text,'UTF8')),'hex')) FROM recovery_cases" |
  db veriforge | admin python -m veriforge.core.recovery_store seal >"$work/seal.json"
digest=$(python3 -c 'import json,sys; print(json.load(sys.stdin)["report_sha256"])' <"$work/seal.json")
client report "$digest"
echo 'Linux control passed. No interruption or replacement exercised.'

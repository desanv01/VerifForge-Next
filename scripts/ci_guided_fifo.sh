#!/usr/bin/env bash
# Disposable Linux runner. All app roles and the scripted HTTP endpoint are network-isolated.
set -euo pipefail
test "$(id -u)" != 0
test "${GITHUB_ACTIONS:-}" = true
work=$(mktemp -d)
prefix="guided-$GITHUB_RUN_ID-$GITHUB_RUN_ATTEMPT"
trap 'docker rm -f "$prefix-api" "$prefix-worker" "$prefix-sim" "$prefix-broker" "$prefix-db" >/dev/null 2>&1 || true' EXIT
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
locked=(--network none --pull never --read-only --cap-drop ALL --security-opt no-new-privileges --pids-limit 128 --memory 640m --cpus 2)
temp=(--tmpfs /tmp:rw,nosuid,nodev,noexec,size=64m)
# Bind mounts are empty, newly allocated directories specific to this run.
chmod 750 "$work/socket" "$work/rpc" "$work/broker"
chmod 755 "$work/artifacts"
docker run --rm --network none --read-only --cap-drop ALL --cap-add CHOWN \
  -v "$work/socket:/socket" -v "$work/rpc:/rpc" -v "$work/broker:/broker" -v "$work/artifacts:/artifacts" \
  --entrypoint sh postgres:16-alpine -ec 'chown 70:70 /socket; chown 1000:1000 /rpc /broker; chown 1:1 /artifacts'
db() { docker exec -i --user 70:70 "$prefix-db" psql -XqAt -v ON_ERROR_STOP=1 -h /socket -U postgres -d "$1"; }
docker run -d "${locked[@]}" "${temp[@]}" --name "$prefix-db" --user 70:70 \
  -v "$work/socket:/socket" -v "$PWD/infra/app/guided:/policy:ro" \
  --tmpfs /var/lib/postgresql/data:rw,uid=70,gid=70,mode=0700,size=256m \
  --entrypoint sh postgres:16-alpine -ec 'initdb -D "$PGDATA" --auth-local peer --auth-host reject --locale=C -E UTF8 >/dev/null
    exec postgres -c listen_addresses= -c unix_socket_directories=/socket -c hba_file=/policy/hba -c ident_file=/policy/ident'
for i in {1..30}; do
  if docker exec --user 70:70 "$prefix-db" pg_isready -h /socket -U postgres; then break; fi
  sleep 1
done
echo 'CREATE DATABASE veriforge' | db postgres
url() { echo "VERIFORGE_DATABASE_URL=postgresql+psycopg://$1@/veriforge?host=/socket"; }
admin() { docker run --rm "${locked[@]}" "${temp[@]}" --user 70:70 -v "$work/socket:/socket:ro" -e "$(url postgres)" "$prefix-app" "$@"; }
admin alembic upgrade head
{ echo "SET vf.guided_mode = 'rehearsal';"; cat infra/app/guided/schema-v1.sql; } | db veriforge
admin python -c 'from veriforge.core import database, catalog
with database.session_factory(database.make_engine()).begin() as s: catalog.seed_catalog(s)'
db veriforge <infra/app/guided/roles.sql
export PYTHONPATH="$GITHUB_WORKSPACE/scripts"
python3 -B -c 'from guided.privacy import GRANTS; print(GRANTS)' | db veriforge | python3 -B -c '
from pathlib import Path
from types import SimpleNamespace
from guided.privacy import verify_roles
import sys
verify_roles(SimpleNamespace(policy=Path("infra/app/guided"),sql=lambda q: sys.stdin.read()))
'
unset PYTHONPATH
db veriforge <<'SQL'
ALTER ROLE vf_api LOGIN;
ALTER ROLE vf_worker LOGIN;
ALTER ROLE vf_guided LOGIN;
SQL
python3 - "$work/control/session.json" <<'PY'
from pathlib import Path
import json, secrets, time, sys
Path(sys.argv[1]).write_text(json.dumps(dict(workspace_id=secrets.token_hex(16), generation=secrets.token_hex(16),
    display_name="Guided CI", port=8000, pairing_code=f"{secrets.randbelow(100000000):08d}",
    compute=True, expires_at=int(time.time()) + 1200)))
PY
docker run -d "${locked[@]}" "${temp[@]}" --name "$prefix-broker" --user 1000:1000 -v "$work/broker:/broker" \
  --tmpfs /data:rw,noexec,nosuid,nodev,size=16m --entrypoint valkey-server valkey/valkey:8.1.4-alpine \
  --port 0 --unixsocket /broker/valkey --unixsocketperm 770 --save '' --appendonly no --maxmemory 64mb --maxmemory-policy noeviction
docker run -d --network none --read-only --cap-drop ALL --security-opt no-new-privileges --pids-limit 128 \
  --memory 2g --cpus 2 --tmpfs /tmp:rw,exec,nosuid,nodev,size=512m --name "$prefix-sim" \
  -v "$work/rpc:/rpc" -e VF_FIFO_RELEASE="$release" "$release"
for i in {1..15}; do
  if docker exec "$prefix-broker" test -S /broker/valkey; then break; fi
  sleep 1
done
common=(--group-add 70 -v "$work/socket:/socket:ro" -v "$work/control:/control:ro" -e VERIFORGE_ARTIFACT_ROOT=/artifacts
        -e VF_SESSION_SHA256="$(sha256sum "$work/control/session.json" | cut -d' ' -f1)" -e VF_FIFO_RELEASE="$release")
docker run -d "${locked[@]}" "${temp[@]}" "${common[@]}" --name "$prefix-worker" --user 1:1 --group-add 1000 \
  -v "$work/artifacts:/artifacts" -v "$work/broker:/broker:ro" -v "$work/rpc:/rpc:ro" -e "$(url vf_worker)" \
  "$prefix-app" python -m veriforge.core.fifo_runtime
docker run -d "${locked[@]}" "${temp[@]}" "${common[@]}" --name "$prefix-api" --user 2:2 \
  -v "$GITHUB_WORKSPACE/scripts/check_guided_fifo.py:/app/scripts/check_guided_fifo.py:ro" \
  -v "$GITHUB_WORKSPACE/scripts/ci_guided_fifo.py:/app/scripts/ci_guided_fifo.py:ro" \
  -v "$work/artifacts:/artifacts:ro" -e "$(url vf_api)" -e VF_GUIDED_MODE=rehearsal -e VF_GUIDED_APP="$(git -C "$GITHUB_WORKSPACE" rev-parse HEAD)" \
  "$prefix-app" python -m veriforge.api.guided_workbench
if ! docker exec -i --user 4:70 "$prefix-api" python -B - <"$GITHUB_WORKSPACE/scripts/ci_guided_fifo.py"; then
  for role in api worker sim db; do docker logs --tail 25 "$prefix-$role"; done
  exit 1
fi
python3 "$GITHUB_WORKSPACE/scripts/check_guided_fifo.py" --sql | db veriforge | \
  docker exec -i --user 4:70 "$prefix-api" python -B /app/scripts/ci_guided_fifo.py --audit
test "$(db veriforge <<'SQL'
SELECT (SELECT version_num FROM alembic_version),
       (SELECT count(*) FROM guided_calls WHERE state='accepted' AND receipt IS NOT NULL),
       (SELECT count(*) FROM guided_feedback),
       (SELECT count(*) FROM guided_runs),
       (SELECT count(*) FROM attempts WHERE execution_status='completed'),
       (SELECT count(*) FROM guided_proposals WHERE round=2),
       (SELECT count(*) FROM guided_runs JOIN guided_proposals p ON proposal_id=p.id WHERE p.round=2),
       has_column_privilege('vf_api','guided_calls','receipt','SELECT'),
       has_table_privilege('vf_history','guided_proposals','INSERT');
SQL
)" = "15edarepairjobs|2|1|3|3|1|0|f|f"
echo 'Verified schema 15, role limits and two scripted responses. No external model call.'

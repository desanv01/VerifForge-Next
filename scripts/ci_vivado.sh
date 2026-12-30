#!/usr/bin/env bash
# Public Verilator control. Synthetic reports only, no vendor software.
set -euo pipefail
test "$(id -u)" != 0
test "$GITHUB_ACTIONS" = true
work=$(mktemp -d)
prefix="vivado-$GITHUB_RUN_ID-$GITHUB_RUN_ATTEMPT"
ci="$GITHUB_WORKSPACE/scripts/ci_vivado.py"
head=$(git rev-parse HEAD)
owned=()
settle() {
  local i id
  if [[ -n "${database:-}" ]]; then
    docker logs "$database" 2>&1 | sed -nE 's/^.*ERROR:  (permission denied for (table|relation|sequence) [a-z_]+|Invalid vivado (transition|event)).*$/PostgreSQL: \1/p' || true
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
docker build --network none --build-arg "BASE=$prefix-tools" -f infra/app/Dockerfile.vivado -t "$prefix-sim" .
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
start_role "${small[@]}" --user 70:70 -v "$work/socket:/socket" -v "$PWD/infra/app/vivado:/policy:ro" \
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
{ echo "SET vf.vivado_workspace='$owner';"; cat infra/app/vivado/schema-v1.sql; } | db veriforge
db veriforge <infra/app/vivado/roles.sql
db veriforge <<'SQL'
BEGIN;
UPDATE vivado_studies SET version = 19;
ROLLBACK;
ALTER ROLE vf_api LOGIN;
ALTER ROLE vf_worker LOGIN;
SQL
test "$(echo "SELECT version,has_any_column_privilege('vf_history','vivado_attempts','INSERT,UPDATE'),has_table_privilege('vf_worker','vivado_decisions','INSERT') FROM vivado_studies" | db veriforge)" = '0|f|f'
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
  "$prefix-app" python -m veriforge.core.vivado_runtime
worker=$id
start_role "${small[@]}" "${common[@]}" --user 2:2 \
  -v "$work/artifacts:/artifacts:ro" -e "$(url vf_api)" "$prefix-app" python -m veriforge.api.vivado_workbench
api=$id
client() { docker exec -i --user 4:70 "$api" python -B - "$@" <"$ci"; }
client exercise
test "$(db veriforge <<'SQL'
SELECT count(*),count(DISTINCT lease),count(DISTINCT job_id),
(SELECT count(*) FROM vivado_files WHERE sha256<>encode(sha256(body),'hex') OR octet_length(body)<>size),
(SELECT count(*) FROM vivado_decisions),
(SELECT count(*) FROM eda_repair_jobs) FROM vivado_attempts WHERE status='completed';
SQL
)" = '2|2|2|0|1|0'
echo "Verified both real public Verilator traces. Vendor reports are synthetic."

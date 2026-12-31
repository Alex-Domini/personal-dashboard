#!/usr/bin/env bash
set +x +v
set -euo pipefail
umask 077

stage='locating the repository'
lock_dir=''
temporary_file=''

cleanup() {
    if [[ -n "$temporary_file" ]]; then rm -f -- "$temporary_file"; fi
    if [[ -n "$lock_dir" ]]; then rmdir -- "$lock_dir"; fi
}

fail() {
    printf 'Setup failed: %s\n' "$1" >&2
    exit 1
}

trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
trap 'fail "$stage"' ERR

root=$(cd -P -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
project='personal-dashboard'
compose=(docker compose --project-name "$project" --project-directory "$root" -f "$root/compose.yaml")
export COMPOSE_DISABLE_ENV_FILE=1
export COMPOSE_REMOVE_ORPHANS=0
unset COMPOSE_ENV_FILES COMPOSE_PROFILES

stage='Docker, Docker Compose with --wait, and curl are required'
command -v docker >/dev/null
command -v curl >/dev/null
docker compose version >/dev/null 2>&1
up_help=$(docker compose up --help 2>/dev/null)
[[ "$up_help" == *--wait-timeout* ]] || fail "$stage"

stage='connect to a local Docker Engine in Linux-container mode'
endpoint=${DOCKER_HOST:-}
if [[ -z "$endpoint" || -n "${DOCKER_CONTEXT:-}" ]]; then
    endpoint=$(docker context inspect --format '{{.Endpoints.docker.Host}}' 2>/dev/null)
fi
[[ "$endpoint" == unix:///* ]] || fail "$stage"
engine=$(docker info --format '{{.OSType}} {{.ServerVersion}}' 2>/dev/null)
[[ "$engine" =~ ^linux\ ([0-9]+)\. && ${BASH_REMATCH[1]} -ge 28 ]] ||
    fail 'a local Docker Engine 28 or newer in Linux-container mode is required'

user_id=$(id -u)
case $(uname -s) in
    Linux) stat_format=(-c '%u %a %h %s');;
    Darwin) stat_format=(-f '%u %Lp %l %z');;
    *) fail 'this script supports Linux and macOS';;
esac

check_path() {
    local path=$1 current
    case "$path/" in
        /*/../*|/*/./*|*//*|"$root/"*) fail 'use an absolute, normalized secret path outside the repository';;
        /*) ;;
        *) fail 'use an absolute secret path outside the repository';;
    esac
    current=$path
    while [[ "$current" != / ]]; do
        [[ ! -L "$current" ]] || fail 'symbolic links are not allowed in secret paths'
        current=$(dirname -- "$current")
    done
}

check_macos_acl() {
    local details
    if [[ ${stat_format[0]} == -f ]]; then
        # A macOS ACL can grant access beyond the Unix mode bits.
        details=$(ls -lde "$1" 2>/dev/null) || fail 'could not check the macOS ACL on the secret path'
        [[ "$details" != *$'\n'* ]] || fail 'the secret path must have no extended ACL'
    fi
}

check_directory() {
    local path=$1 owner mode links size
    check_path "$path"
    [[ -d "$path" ]] || fail 'the secret directory does not exist'
    read -r owner mode links size <<< "$(stat "${stat_format[@]}" "$path" 2>/dev/null)"
    [[ "$owner" == "$user_id" && "$mode" == 700 ]] || fail 'the secret directory must be owned by the current user and have mode 0700'
    check_macos_acl "$path"
}

check_secret() {
    local path=$1 name=$2 owner mode links size
    check_path "$path"
    check_directory "$(dirname -- "$path")"
    [[ -f "$path" ]] || fail "$name must point to a regular file"
    read -r owner mode links size <<< "$(stat "${stat_format[@]}" "$path" 2>/dev/null)"
    case "$mode" in
        400|600|444) ;;
        *) fail "$name has unsafe file permissions";;
    esac
    [[ "$owner" == "$user_id" && "$links" == 1 ]] || fail "$name must be owned by the current user and have a single link"
    check_macos_acl "$path"
    [[ "$size" == 64 || "$size" == 65 ]] || fail "$name must contain 64 lowercase hex characters"
    LC_ALL=C awk 'NR != 1 || length($0) != 64 || /[^0-9a-f]/ { bad = 1; exit } END { exit (bad || NR != 1) }' "$path" 2>/dev/null ||
        fail "$name must contain 64 lowercase hex characters"
}

stage='prepare the private setup directory'
secret_dir=${HOME:?HOME is required}/.config/personal-dashboard/secrets
check_path "$secret_dir"
mkdir -p -- "$secret_dir" 2>/dev/null
check_directory "$secret_dir"
if ! mkdir -- "$secret_dir/.setup.lock" 2>/dev/null; then
    fail 'another setup is running or an interrupted setup left .setup.lock in the secret directory'
fi
lock_dir=$secret_dir/.setup.lock

stage='check whether the PostgreSQL volume already exists'
volume="${project}_pgdata"
volumes=$(docker volume ls --filter "name=$volume" --format '{{.Name}}' 2>/dev/null)
volume_exists=false
if [[ $'\n'"$volumes"$'\n' == *$'\n'"$volume"$'\n'* ]]; then volume_exists=true; fi

names=(DASHBOARD_DB_PASSWORD_FILE DASHBOARD_DB_MIGRATOR_PASSWORD_FILE DASHBOARD_DB_APP_PASSWORD_FILE)
paths=("${DASHBOARD_DB_PASSWORD_FILE:-}" "${DASHBOARD_DB_MIGRATOR_PASSWORD_FILE:-}" "${DASHBOARD_DB_APP_PASSWORD_FILE:-}")
managed=false
if [[ -z "${paths[0]}${paths[1]}${paths[2]}" ]]; then
    managed=true
    paths=("$secret_dir/db-admin-password.txt" "$secret_dir/db-migrator-password.txt" "$secret_dir/db-app-password.txt")
elif [[ -z "${paths[0]}" || -z "${paths[1]}" || -z "${paths[2]}" ]]; then
    fail 'set all three secret path variables together'
fi
[[ "${paths[0]}" != "${paths[1]}" && "${paths[0]}" != "${paths[2]}" && "${paths[1]}" != "${paths[2]}" ]] ||
    fail 'use a separate secret file for each database role'

for index in 0 1 2; do
    path=${paths[index]}
    check_path "$path"
    if [[ -e "$path" ]]; then
        check_secret "$path" "${names[index]}"
    elif $volume_exists; then
        fail "restore the existing secret for ${names[index]} before using the PostgreSQL volume"
    elif ! $managed; then
        fail "the supplied file for ${names[index]} does not exist"
    fi
    export "${names[index]}=$path"
done

for index in 0 1 2; do
    path=${paths[index]}
    if [[ ! -e "$path" ]]; then
        stage="create the secret for ${names[index]}"
        temporary_file=$(mktemp "$secret_dir/.secret.XXXXXXXX" 2>/dev/null)
        LC_ALL=C od -An -v -N 32 -t x1 /dev/urandom | LC_ALL=C tr -d '[:space:]' > "$temporary_file"
        check_secret "$temporary_file" "${names[index]}"
        chmod 0444 "$temporary_file"
        ln -- "$temporary_file" "$path" 2>/dev/null
        rm -- "$temporary_file"
        temporary_file=''
        check_secret "$path" "${names[index]}"
    fi
done

run_step() {
    stage=$1
    shift
    printf '%s\n' "$stage"
    "$@" >/dev/null 2>&1 || fail "$stage"
}

check_mount() {
    local service=$1 destination=$2 expected=$3 ids container mounts mount_path source
    stage="verify existing $service secret mount"
    ids=$("${compose[@]}" ps --all --quiet "$service" 2>/dev/null)
    for container in $ids; do
        mounts=$(docker inspect --format '{{range .Mounts}}{{println .Destination .Source}}{{end}}' "$container" 2>/dev/null)
        source=''
        while IFS=' ' read -r mount_path source; do
            if [[ "$mount_path" == "$destination" ]]; then break; fi
            source=''
        done <<< "$mounts"
        case "$source" in
            "$expected"|"/host_mnt$expected"|"/run/desktop/mnt/host$expected") ;;
            *) fail "the existing $service container mounts a different secret file";;
        esac
    done
}

run_step 'Validate Docker Compose configuration' "${compose[@]}" --profile setup --profile migrations config --quiet
check_mount db /run/secrets/db_admin_password "${paths[0]}"
check_mount app /run/secrets/db_app_password "${paths[2]}"
run_step 'Validate secret files in db-setup' "${compose[@]}" run --rm -T --no-deps db-setup --validate-only

probe='from pathlib import Path; import sys; from app.core.database import read_db_password; read_db_password(Path(sys.argv[1]))'
run_step 'Check migration secret inside its container' "${compose[@]}" run --build --rm -T --no-deps --entrypoint python migrate -c "$probe" /run/secrets/db_migrator_password
run_step 'Check application secret inside its container' "${compose[@]}" run --build --rm -T --no-deps --entrypoint python app -c "$probe" /run/secrets/db_app_password
run_step 'Start PostgreSQL and wait for its healthcheck' "${compose[@]}" up -d --no-recreate --wait --wait-timeout 120 db
run_step 'Configure PostgreSQL roles' "${compose[@]}" run --rm -T --no-deps db-setup
run_step 'Apply Alembic migrations' "${compose[@]}" run --rm -T --no-deps migrate
run_step 'Start the dashboard and Nginx' "${compose[@]}" up -d --no-recreate --wait --wait-timeout 120 --build db app nginx

stage='check http://127.0.0.1:8080/health through Nginx'
for attempt in 1 2 3 4 5; do
    if response=$(curl --silent --fail --noproxy '*' --max-time 3 --write-out '\n%{http_code}' http://127.0.0.1:8080/health 2>/dev/null) &&
        [[ "$response" == $'{"status":"ok"}\n200' ]]; then
        printf '%s\n' 'Personal Dashboard is ready at http://127.0.0.1:8080/'
        exit 0
    fi
    if [[ "$attempt" != 5 ]]; then sleep 1; fi
done
fail "$stage"

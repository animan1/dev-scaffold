#!/usr/bin/env bash
set -Eeuo pipefail

: "${RESTIC_REPOSITORY:?RESTIC_REPOSITORY is required}"
: "${RESTIC_PASSWORD:?RESTIC_PASSWORD is required}"

readonly PGHOST="${PGHOST:-db}"
readonly BACKUP_HOST="${BACKUP_HOST:-production}"
readonly BACKUP_TAG="${BACKUP_TAG:-postgres}"
readonly ROLLBACK_SCOPE="${BACKUP_TAG}-rollback"
readonly BACKUP_FILENAME="${BACKUP_FILENAME:-database.dump}"
readonly BACKUP_STATUS_DIR="${BACKUP_STATUS_DIR:-/backup-status}"
VERIFICATION_DB=""
RESTORE_FILE=""

share_new_repository() {
  find "$1" -mindepth 1 -type f -exec chmod g+r '{}' + || return
  find "$1" -mindepth 1 -type d -exec chmod 2770 '{}' +
}

record_success() {
  local marker="$1"
  record_timestamp "${marker}" "$(date -u +%s)"
}

record_timestamp() {
  local marker="$1"
  local timestamp="$2"
  local temporary_marker
  mkdir -p "${BACKUP_STATUS_DIR}"
  temporary_marker="${BACKUP_STATUS_DIR}/.${marker}.$$"
  printf '%s\n' "${timestamp}" >"${temporary_marker}"
  mv "${temporary_marker}" "${BACKUP_STATUS_DIR}/${marker}"
}

record_unavailable() {
  record_timestamp "$1" "unavailable"
}

record_latest_snapshot() {
  local snapshot_time
  local snapshot_timestamp
  if ! snapshot_time="$(
    restic snapshots --latest 1 --json --no-lock \
      --host "${BACKUP_HOST}" \
      --tag "${BACKUP_TAG}" --tag "${ROLLBACK_SCOPE}" \
      | jq -er '.[0].time'
  )"; then
    record_unavailable "last-backup"
    return 1
  fi
  if ! snapshot_timestamp="$(date --date="${snapshot_time}" +%s)"; then
    record_unavailable "last-backup"
    return 1
  fi
  record_timestamp "last-backup" "${snapshot_timestamp}"
}

inspect_repository() {
  if ! open_repository || ! record_latest_snapshot; then
    record_unavailable "last-backup"
    echo "Unable to record the latest recoverable database snapshot." >&2
    return 1
  fi
}

initialize_repository() {
  if [[ "${RESTIC_REPOSITORY}" -ef /publication ]]; then
    echo "Working and publication repositories must be separate." >&2
    return 1
  fi
  if open_repository; then
    clear_stale_locks "${RESTIC_REPOSITORY}"
    return
  fi
  echo "No readable backup repository was found; attempting first-time initialization." >&2
  local init_options=()
  if [[ -f /publication/config ]]; then
    clear_stale_locks /publication || return
    init_options=(--from-repo /publication --copy-chunker-params)
  fi
  if ! RESTIC_FROM_PASSWORD="${RESTIC_PASSWORD}" restic init "${init_options[@]}"; then
    echo "Backup repository initialization failed." >&2
    echo "If the repository already exists, check RESTIC_PASSWORD," >&2
    echo "RESTIC_REPOSITORY, and the provider credentials." >&2
    exit 1
  fi
  if [[ "${RESTIC_REPOSITORY}" == "/backups" ]]; then
    # Restic uses group-read access on config to keep future objects shared.
    # Only adjust objects from this first initialization, never an existing repo.
    share_new_repository /backups
  fi
}

open_repository() {
  local attempt
  local output=""
  for attempt in 1 2 3; do
    if output="$(restic cat config --no-lock 2>&1)"; then
      return 0
    fi
    if [[ "${attempt}" != "3" ]]; then
      sleep 2
    fi
  done

  echo "Unable to open the existing backup repository after 3 attempts." >&2
  echo "Check RESTIC_PASSWORD, RESTIC_REPOSITORY," >&2
  echo "and the provider credentials. Restic reported:" >&2
  echo "${output}" >&2
  return 1
}

clear_stale_locks() {
  echo "Checking for stale Restic locks before repository access." >&2
  restic -r "$1" unlock >&2
}

require_repository() {
  open_repository || exit 1
  clear_stale_locks "${RESTIC_REPOSITORY}" || exit 1
}

copy_repository() (
  local publication="${BACKUP_PUBLICATION_REPOSITORY?Set the backup publication repository}"
  [[ -n "${publication}" ]] || return 0
  if [[ "${RESTIC_REPOSITORY}" -ef "${publication}" ]]; then
    echo "Source and publication repositories must be separate." >&2
    exit 1
  fi
  if [[ ! -f "${publication}/config" ]]; then
    if [[ -n "$(find "${publication}" -mindepth 1 -print -quit)" ]]; then
      echo "Refusing to initialize a nonempty publication directory." >&2
      exit 1
    fi
    RESTIC_FROM_PASSWORD="${RESTIC_PASSWORD}" restic -r "${publication}" init \
      --from-repo "${RESTIC_REPOSITORY}" --copy-chunker-params || exit
    share_new_repository "${publication}" || exit
  else
    clear_stale_locks "${publication}" || exit
  fi
  echo "Copying snapshots to the publication repository." >&2
  RESTIC_FROM_PASSWORD="${RESTIC_PASSWORD}" restic -r "${publication}" copy \
    --from-repo "${RESTIC_REPOSITORY}" --host "${BACKUP_HOST}" \
    --tag "${BACKUP_TAG}" --tag "${ROLLBACK_SCOPE}" >&2 || exit
  echo "Checking publication repository integrity." >&2
  restic -r "${publication}" check --retry-lock 30s >&2
)

postgres_credentials() {
  : "${POSTGRES_USER:?POSTGRES_USER is required}"
  : "${POSTGRES_DB:?POSTGRES_DB is required}"
  export PGPASSWORD="${POSTGRES_PASSWORD:?POSTGRES_PASSWORD is required}"
}

backup_stream() {
  case "${BACKUP_DATABASE_BACKEND:?Set the backup database backend}" in
    postgresql)
      postgres_credentials
      pg_dump --host "${PGHOST}" --username "${POSTGRES_USER}" \
        --format custom --no-owner --no-privileges "${POSTGRES_DB}"
      ;;
    sqlite) cat ;;
    *) echo 'Unsupported backup database backend.' >&2; return 1 ;;
  esac
}

lock_worker() {
  mkdir -p "${BACKUP_STATUS_DIR}" || return
  exec 9>"${BACKUP_STATUS_DIR}/retention.lock" || return
  if ! flock -n 9; then
    echo "Another backup operation holds the worker lock. Check worker logs before retrying." >&2
    return 1
  fi
}

update_release() (
  lock_worker || return
  if [[ "$1" == pause ]]; then
    record_timestamp application-release pending
  else
    [[ "${BACKUP_RELEASE_REVISION:-}" =~ ^[0-9a-f]{40}$ ]] || return 1
    [[ "${BACKUP_BACKEND_IMAGE:-}" =~ ^sha256:[0-9a-f]{64}$ ]] || return 1
    record_timestamp application-release "${BACKUP_RELEASE_REVISION} ${BACKUP_BACKEND_IMAGE} ${2:-}"
  fi
)

backup_once() (
  lock_worker || return
  local commit="${BACKUP_RELEASE_REVISION:-}" image="${BACKUP_BACKEND_IMAGE:-}"
  local recorded_commit recorded_image checkout
  local release_file="${BACKUP_STATUS_DIR}/application-release"
  if [[ -s "${release_file}" ]]; then
    read -r recorded_commit recorded_image checkout <"${release_file}" || return 1
    if [[ "${recorded_commit}" == pending ]]; then
      [[ "${1:-}" != scheduled ]] || return 1
      commit=unknown
    elif [[ "${1:-}" == scheduled ]]; then
      commit="${recorded_commit}"
      image="${recorded_image}"
      if [[ -n "${checkout}" ]]; then
        commit="$(git -c safe.directory="${checkout}" --git-dir="${checkout}" rev-parse HEAD)" || return 1
      fi
    elif [[ -z "${image}" && "${commit}" == "${recorded_commit}" ]]; then
      image="${recorded_image}"
    elif [[ "${image}" != "${recorded_image}" || ( -z "${checkout}" && "${commit}" != "${recorded_commit}" ) ]]; then
      commit=unknown
    fi
  fi
  if ! [[ "${commit}" =~ ^[0-9a-f]{40}$ && "${image}" =~ ^sha256:[0-9a-f]{64}$ ]]; then
    commit=unknown
  fi
  echo "Opening the working backup repository." >&2
  initialize_repository || return

  local snapshot_id tag
  local snapshot_tags=(--tag "${BACKUP_TAG}") keep_tags=()
  local rollback_tag="${BACKUP_ROLLBACK_TAG:-}"
  local previous_tag="${BACKUP_PREVIOUS_ROLLBACK_TAG:-}"
  if [[ "${commit}" != unknown && -n "${rollback_tag}" ]]; then
    [[ "${rollback_tag}" =~ ^rollback:[0-9a-f]{32}$ ]] || return 1
    [[ -z "${previous_tag}" || "${previous_tag}" =~ ^rollback:[0-9a-f]{32}$ ]] || return 1
    # Older workers that select only BACKUP_TAG cannot prune a rollback snapshot.
    snapshot_tags=(--tag "${ROLLBACK_SCOPE}" --tag "${rollback_tag}")
  fi
  snapshot_tags+=(--tag "release-revision:${commit}")
  if [[ "${commit}" != unknown ]]; then
    local release_identity
    release_identity="$(printf '{"backend": "%s"}' "${image}" | sha256sum)" || return
    snapshot_tags+=(--tag "release-identity:${release_identity%% *}")
  fi
  echo "Capturing the database snapshot." >&2
  snapshot_id="$(
    backup_stream \
      | restic backup \
        --json --quiet \
        --stdin \
        --stdin-filename "${BACKUP_FILENAME}" \
        --host "${BACKUP_HOST}" \
        "${snapshot_tags[@]}" \
      | jq -ser 'last | select(.message_type == "summary") | .snapshot_id | strings | select(test("^[0-9a-f]{64}$"))'
  )" || return

  if [[ "${commit}" != unknown && -n "${rollback_tag}" ]]; then
    record_timestamp rollback-tags "$(printf '%s\n' "${previous_tag}" "${rollback_tag}")" || return
  fi
  if [[ -e "${BACKUP_STATUS_DIR}/rollback-tags" ]]; then
    while IFS= read -r tag; do
      [[ -n "${tag}" ]] || continue
      [[ "${tag}" =~ ^rollback:[0-9a-f]{32}$ ]] || return 1
      keep_tags+=(--keep-tag "${tag}")
    done <"${BACKUP_STATUS_DIR}/rollback-tags"
  fi
  echo "Applying backup retention." >&2
  restic forget \
    --host "${BACKUP_HOST}" \
    --tag "${BACKUP_TAG}" --tag "${ROLLBACK_SCOPE}" \
    --keep-daily "${BACKUP_KEEP_DAILY:-7}" \
    --keep-weekly "${BACKUP_KEEP_WEEKLY:-4}" \
    --keep-monthly "${BACKUP_KEEP_MONTHLY:-6}" \
    "${keep_tags[@]}" --prune >&2 || return
  echo "Checking working repository integrity." >&2
  restic check --retry-lock 30s >&2 || return
  copy_repository || return
  record_latest_snapshot || return
  printf 'BACKUP_SNAPSHOT_REVISION=%s\n' "${commit}"
  printf 'BACKUP_SNAPSHOT_ID=%s\n' "${snapshot_id}"
)

create_verification_database() {
  local attempt
  local candidate
  local create_output=""
  local suffix
  for attempt in 1 2 3 4 5; do
    suffix="$(od -An -N12 -tx1 /dev/urandom | tr -d ' \n')"
    candidate="backup_restore_verify_${suffix}"
    if create_output="$(
      createdb \
        --host "${PGHOST}" \
        --username "${POSTGRES_USER}" \
        "${candidate}" 2>&1
    )"; then
      VERIFICATION_DB="${candidate}"
      return 0
    fi
  done

  echo "Unable to create an isolated verification database after 5 attempts." >&2
  echo "PostgreSQL reported:" >&2
  echo "${create_output}" >&2
  return 1
}

verify_restore() (
  lock_worker || return
  require_repository

  cleanup() {
    if [[ -z "${VERIFICATION_DB}" ]]; then
      return
    fi
    dropdb \
      --host "${PGHOST}" \
      --username "${POSTGRES_USER}" \
      --if-exists \
      "${VERIFICATION_DB}" >/dev/null 2>&1 || true
  }
  trap cleanup EXIT INT TERM

  cleanup
  create_verification_database
  restic dump \
    --host "${BACKUP_HOST}" \
    --tag "${BACKUP_TAG}" --tag "${ROLLBACK_SCOPE}" \
    latest "${BACKUP_FILENAME}" \
    | pg_restore \
        --host "${PGHOST}" \
        --username "${POSTGRES_USER}" \
        --dbname "${VERIFICATION_DB}" \
        --no-owner \
        --no-privileges \
        --exit-on-error

  psql \
    --host "${PGHOST}" \
    --username "${POSTGRES_USER}" \
    --dbname "${VERIFICATION_DB}" \
    --tuples-only \
    --command "SELECT current_database()" >/dev/null
  record_success "last-restore-verification"
  echo "Backup restored successfully into temporary database ${VERIFICATION_DB}."
  cleanup
  trap - EXIT INT TERM
)

list_snapshots() {
  require_repository
  restic snapshots --no-lock --host "${BACKUP_HOST}" --tag "${BACKUP_TAG}" --tag "${ROLLBACK_SCOPE}"
}

restore_database() {
  if [[ "${BACKUP_RESTORE_CONFIRMATION:-}" != "restore-production-database" ]]; then
    echo "Refusing to replace the configured database without confirmation." >&2
    exit 1
  fi
  if [[ "${POSTGRES_DB}" =~ ^(postgres|template0|template1)$ ]]; then
    echo "Refusing to replace reserved PostgreSQL database ${POSTGRES_DB}." >&2
    exit 1
  fi
  lock_worker || return

  require_repository
  cleanup_restore_file() {
    if [[ -n "${RESTORE_FILE}" ]]; then
      rm -f "${RESTORE_FILE}"
    fi
  }
  trap cleanup_restore_file EXIT INT TERM

  RESTORE_FILE="$(mktemp)"
  restic dump \
    --host "${BACKUP_HOST}" \
    --tag "${BACKUP_TAG}" --tag "${ROLLBACK_SCOPE}" \
    "${BACKUP_RESTORE_SNAPSHOT:-latest}" "${BACKUP_FILENAME}" \
    >"${RESTORE_FILE}"
  pg_restore --list "${RESTORE_FILE}" >/dev/null
  record_timestamp application-release pending || return 1

  dropdb \
    --host "${PGHOST}" \
    --username "${POSTGRES_USER}" \
    --maintenance-db postgres \
    --force \
    --if-exists \
    "${POSTGRES_DB}"
  createdb \
    --host "${PGHOST}" \
    --username "${POSTGRES_USER}" \
    --maintenance-db postgres \
    "${POSTGRES_DB}"
  pg_restore \
    --host "${PGHOST}" \
    --username "${POSTGRES_USER}" \
    --dbname "${POSTGRES_DB}" \
    --no-owner \
    --no-privileges \
    --exit-on-error \
    "${RESTORE_FILE}"
  echo "Configured database restored from snapshot ${BACKUP_RESTORE_SNAPSHOT:-latest}."
  cleanup_restore_file
  trap - EXIT INT TERM
}

watch() {
  local backup_interval="${BACKUP_INTERVAL_SECONDS:-86400}"
  local inspection_interval="${BACKUP_INSPECTION_INTERVAL_SECONDS:-900}"
  local next_backup_at=0
  local now
  local retry_interval="${BACKUP_RETRY_INTERVAL_SECONDS:-${inspection_interval}}"
  if ! [[ "${backup_interval}" =~ ^[1-9][0-9]*$ ]]; then
    echo "BACKUP_INTERVAL_SECONDS must be a positive integer." >&2
    return 1
  fi
  if ! [[ "${inspection_interval}" =~ ^[1-9][0-9]*$ ]]; then
    echo "BACKUP_INSPECTION_INTERVAL_SECONDS must be a positive integer." >&2
    return 1
  fi
  if ! [[ "${retry_interval}" =~ ^[1-9][0-9]*$ ]]; then
    echo "BACKUP_RETRY_INTERVAL_SECONDS must be a positive integer." >&2
    return 1
  fi
  if (( retry_interval > backup_interval )); then
    retry_interval="${backup_interval}"
  fi
  # Startup requests a pre-migration capture as soon as Compose reports the worker running.
  next_backup_at=$(( $(date -u +%s) + retry_interval ))
  while true; do
    now="$(date -u +%s)"
    if (( now >= next_backup_at )); then
      if backup_once scheduled && verify_restore; then
        next_backup_at=$((now + backup_interval))
      else
        echo "Scheduled database backup or restore verification failed." >&2
        echo "Retrying in ${retry_interval} seconds." >&2
        next_backup_at=$((now + retry_interval))
      fi
    elif ! inspect_repository; then
      echo "Scheduled backup repository inspection failed." >&2
    fi
    sleep "${inspection_interval}"
  done
}

case "${1:-watch}" in
  verify|restore|watch) postgres_credentials ;;
esac

case "${1:-watch}" in
  pause|record-release) update_release "$@" ;;
  once) backup_once ;;
  verify) verify_restore ;;
  inspect) inspect_repository ;;
  snapshots) list_snapshots ;;
  restore) restore_database ;;
  watch) watch ;;
  *)
    echo "Usage: scaffold-backup [once|verify|inspect|snapshots|restore|watch]" >&2
    exit 2
    ;;
esac

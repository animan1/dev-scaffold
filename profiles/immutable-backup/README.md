# Immutable backup profile

This default profile provides one application-independent, non-root image for
backup and recovery tooling. It combines immutable inputs for:

- PostgreSQL 16.10 Bookworm, supplying version-compatible `pg_dump` and
  `pg_restore` clients;
- Restic 0.19.1, supplying encrypted and versioned repository snapshots; and
- rclone 1.74.4, supplying a transport boundary for a project-selected remote.

The image ships the [backup worker](backup.sh). Compose supplies its schedule,
credentials and storage at runtime. Keep credentials and provider configuration
out of the image.

## Select the profile

The backup profile is independent of `SCAFFOLD_PROFILE` and enabled by default in
the committed `deploy/.env.common` file:

```make
SCAFFOLD_BACKUP_PROFILE=immutable-backup
CI_BACKUP_PROFILES=immutable-backup
```

Leave `SCAFFOLD_BACKUP_PROFILE` as `none` when the project does not use the
profile. Set `CI_BACKUP_PROFILES` to an empty value when a derived repository
does not need scaffold CI to exercise the catalog entry.

## Adopt the profile

Both application profiles share the same worker. Before enabling scheduled
backups, check these settings in the prepared environment:

- Confirm that `BACKUP_DATABASE_HOST` (default `db`), the database name and
  credentials reach the PostgreSQL database the application writes to.
  The application and worker share `POSTGRES_DB`, `POSTGRES_USER` and `POSTGRES_PASSWORD`.
- Keep `BACKUP_HOST` and `BACKUP_TAG` stable when replacing a host so snapshot
  discovery finds the same deployment. Use separate publication directories
  for dev and prod. Keep the repository password available off-host and arrange
  transport of the publication repository.
- Review `BACKUP_INTERVAL_SECONDS` and the daily, weekly and monthly retention
  counts in [compose.yml](compose.yml). After a failed backup or restore test,
  the worker caps the retry delay at the backup interval.

Follow [database backup and recovery](../../docs/makefile-workflows.md#4-database-backup-and-recovery)
for development opt-in and operator commands. Use `make snapshots-prod` to list
recovery points, `make inspect-backup-prod` to refresh repository freshness and
`make backup-test-prod` to test a restore in a temporary database on the same server.

The database dump excludes uploaded media and other application files. Each
project must coordinate their recovery with the database snapshot and verify
the restored application before reopening traffic. See [disaster recovery on
a new host](../../docs/makefile-workflows.md#6-disaster-recovery-on-a-new-host).

## Prepare production storage

Bare `make prepare-prod` prepares backup inputs and host storage. `make build`
builds the backup image. `make up-prod` initializes its status storage and starts the
scheduled worker after the database is healthy. Startup captures before
migration. The worker waits one retry interval before its first scheduled
capture and restore test so it does not race startup.
Working storage uses the persistent Compose `backup_working` volume at `/backups`;
preparation does not ask for a working host path or create Docker volumes.
Preparation asks only for `BACKUP_PUBLICATION_PATH`, suggesting
`~/.local/share/<checkout-name>/backups-publication`, and saves the selection privately.
The directory prompt supports Tab completion (including paths with spaces) and `~`.
Values already supplied there, in the environment, or as Make arguments are
honored; unattended preparation requires the path upfront.
Local backups alone do not survive loss of the host.

Interactive `make prepare-prod` saves the selected path and default namespaced
group, resolves its GID, and validates/prepares directory permissions. No manual
env-file edit is required for that flow.
For persistent unattended inputs or explicit overrides, add these non-secret
settings to `deploy/.env.prod` (or the file selected by `PROD_ENV_FILE`):

```dotenv
BACKUP_PUBLICATION_PATH="/absolute/host/publication/cuplr"
BACKUP_GROUP="cuplr-backup"
```

Alternatively supply Make arguments, for example

```sh
make prepare-prod BACKUP_PUBLICATION_PATH=/absolute/host/publication/cuplr BACKUP_GROUP=cuplr-backup
```

or export those variables in the shell before running Make.

The worker mounts managed working storage at `/backups` for the encrypted
Restic repository (`BACKUP_REPOSITORY=/backups`), and `BACKUP_PUBLICATION_PATH` at
`/publication` for its independent publication repository. Preparation prompts
for the latter when absent. An existing explicit `BACKUP_LOCAL_PATH` remains a
bind mount, unchanged; do not remove it to switch storage without a planned
migration. Legacy bind and publication paths must remain separate and non-nested.
For an interrupted first setup with an empty working directory, remove the saved
`BACKUP_LOCAL_PATH` entry to select managed storage. Do not remove it for an
existing repository without first preserving its history and recovery key.
The same capture, validation,
and restore commands work on a laptop or server. Host tooling owns off-host
publication and its credentials; the scaffold does not configure a provider,
mount host transport credentials, or prepare an rclone directory. Off-host
publication is not automated by this workflow.

After each source backup is pruned and checked, the container runs native
`restic copy` into the publication repository and checks that repository before
reporting success. The first copy initializes it with the source chunker settings
and the existing `BACKUP_PASSWORD`; no new recovery secret is introduced. Repeated
copies skip snapshots already copied. Publication snapshots survive source
pruning; this workflow never forgets or prunes publication history.

Infra consumes only the publication directory's native files, excluding Restic's
runtime `locks/` directory, and owns transfer timing/coordination. No host-installed
Restic, transport credentials in the container, or additional completion protocol
is required. `make backup-prod` waits for the complete containerized backup/copy
cycle and prints `BACKUP_SNAPSHOT_ID=<full working-repository ID>` on success.
The scheduled worker performs the same cycle. Copy failure fails that
cycle. Publication snapshot IDs can differ from source IDs; after retrieval,
select IDs from the retrieved repository with the normal snapshot/restore tools.
Pre-migration backups receive a rollback tag at creation. Retention protects
the new snapshot and the preceding recorded rollback point during the update.
The next revision-changing backup replaces the older protection. Both snapshots
remain visible through `make snapshots-prod`.
Map only `BACKUP_PUBLICATION_PATH` into host transport; keep any legacy working
`BACKUP_LOCAL_PATH` outside that transported tree. Existing repositories are not
moved or remapped automatically.

The [infra backup transport boundary](https://github.com/animan1/cranescastle-infra/blob/main/docs/backup-transport.md)
defines publication/retrieval ownership and transfer verification. Its capture
metadata is optional; this profile hands off the native publication repository.

If the existing repository is already in infra's transported directory, retain
it as `BACKUP_PUBLICATION_PATH` and use managed working storage before
restarting the worker with this version. A new working repository adopts the
existing publication repository's chunker settings; its historical snapshots
stay in place. Stop the old worker before changing these mappings so it cannot
continue pruning the publication directory.

## Interrupted operations and locks

Manual capture, migration snapshots and restore tests use Compose exec in the
scheduled worker. They share its hostname and process list. An overlapping
capture or verification fails promptly on the shared worker lock. Check
`make logs-prod-backup` for the scheduled operation and the initiating terminal
for manual progress. A crash releases the operating system lock when the last
process holding it exits. Database replacement stops the worker and runs in
a separate container with the same lock.

Before capture, the worker runs Restic's standard `unlock` on the working
repository and before copying on the existing publication repository. Restic
decides which locks are stale. A recreated container may have to wait for a
previous container's lock to age out. Integrity checks wait up to 30 seconds
for an active lock. If a lock persists, check its owner before retrying.
Keep a single writer for each repository, exclude `locks/` from synchronization
and let Restic manage its own lock files. A filesystem I/O error while reading
a key requires restoring access to the storage.

CI verifies the exact backup image in the immutable-backup profile job.
The component-maintenance and focused exercise commands are:

```sh
make backup-images-digests
make backup-image-versions
make verify-backup-image
```

`backup-images-digests` pulls the declared version tags and prints current
registry digests for dependency review. Updating a component requires changing
the versioned source and immutable digest declarations together.

When this profile is enabled, `make prepare-prod` also validates the worker's
required database and repository inputs. Supply `BACKUP_PASSWORD` in the private
production env file or existing environment; recovery requires the original key.
In a terminal, Enter at `BACKUP_PASSWORD` generates a strong random key for new
storage and saves it privately without logging it. Preserve that key separately
for disaster recovery. Generation refuses nonempty bind/publication storage,
an existing working volume, custom repositories, or an unavailable Docker metadata
check; those cases require the original key. It never creates a volume to check it.
Unattended runs require the password upfront and fail clearly
when absent. Existing supplied credentials are preserved without prompting.
Preparation never replaces an existing key, initializes a repository, or
authenticate to remote storage. Without the profile, backup inputs are not required.

Preparation preserves the host directory's owner. The worker keeps its dedicated
UID and uses a namespaced host group, `<Compose-project>-backup` by default
(override with `BACKUP_GROUP`). Separate tenants get separate groups and GIDs;
the worker uses the group's resolved GID, saved as `BACKUP_RUNTIME_GID`.
Preparation creates a missing group and adds the operator when necessary using
displayed administrator commands (`dseditgroup` on macOS, `groupadd`/`usermod` on
Linux). Open a new login session after membership changes. Once membership is
active, routine preparation of an operator-owned directory needs no sudo.
Mode 2770 permits operator/worker access and excludes other users; additional
consuming services must share that tenant group.
New local Restic repositories enable [group access](https://restic.readthedocs.io/en/stable/030_preparing_a_new_repo.html#group-accessible-repositories)
for subsequent backup contents as well. Existing repositories are not recursively
changed. Targeted permission changes on another owner's directory may require
`sudo`; preparation prints each exact, shell-quoted privileged command before
invoking sudo with its standard password prompt.
Nonempty repositories with a different group require an explicit migration.
Preparation does not recursively change existing backup data ownership.

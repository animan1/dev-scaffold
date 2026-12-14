# Makefile workflows

Proposed workflows for the Makefile redesign, using the command convention in
[the command contract](makefile-design.md). These are design examples,
not instructions for the current implementation. Existing command definitions
remain authoritative; the examples add no implicit build, test, or deploy steps.

## 0. First-time installation

Infra prepares the host with Git, Make, and Docker with Compose, then obtains
the tenant's deployment checkout. From that
checkout, inspect the selected profiles:

```sh
make help
make profiles
```

Run `make setup` on hosts that will develop or validate source. Prepare
configuration with `prepare-<env>` for the intended environment:

```sh
make prepare-<env>
```

Preparation creates `deploy/.env.<env>` from its template when missing and
preserves existing values. Development backups stay off unless enabled in
the dev env file.

After upgrading an existing production checkout, run `make prepare-prod` before
other release commands to update the private env file for the shared Make and
Compose configuration.

This command uses scaffold templates and tenant extensions for private inputs:
project identity, ports/ingress, application/database secrets, and backup
storage/keys when enabled. Supply required external credentials and ingress
inputs, then rerun preparation to validate them. Production also needs durable
`DEPLOYMENT_STATE_DIR` storage. Set this host path in the environment or on the
Make command line to override the default (`$XDG_STATE_HOME/dev-scaffold` or
`~/.local/state/dev-scaffold`). Recovery uses the original identity and secrets.

Continue with workflow 1 for development, workflow 2 for a local production
build, workflow 3 for a published release, or workflow 6 for recovery. These
workflows own image selection, database initialization/migration, and startup;
first-time preparation leaves the application stopped.

## 1. Local dev lifecycle

On the development host, with source and development configuration available:

```sh
make up-dev
make verify-dev
make down-dev
```

The application runs from source in `<project>-dev`. Repeat `up-dev` and
`verify-dev` after code changes when needed. `down-dev` retains development data
for the next startup. No production-image build or registry transfer is needed.

Use `make help` for command discovery. To opt into local Git hooks:

```sh
make setup
make hooks
```

To inspect the selected profiles and configured validation matrix:

```sh
make profiles
```

During code changes, run individual source gates as needed:

```sh
make format-check
make lint
make typecheck
make migrations-check
make framework-check
make test
```

Use `make format` for formatting and fixes, or `make check` for the complete gate.
Use `make check` to reproduce the installed pre-commit validation, or
`make ci-ephemeral` for the complete source and ephemeral release acceptance sequence.

For local cache troubleshooting, use `make clean`.

For an intentional dependency update, edit the declared package constraints or
image source versions, then resolve their locks and pins:

```sh
make deps-lock
make setup
make check
```

Commit dependency declarations, lockfiles, and image digest pins together before
building a release. Use workflow 2's build and ephemeral validation for the
updated images; `image-check` also reports their installed tool versions.

After an intentional model change:

```sh
make migrations
make check
make migrate-dev
make verify-dev
```

Commit model changes and migration files together before building a release.
For interactive administration of the running development application, use
`make superuser-dev` to create an administrator account.

## 2. Local prod lifecycle

On one host, with the intended source committed and production configuration
available, run in order and stop at the first failure:

```sh
make setup
make check
make build
make image-check
make up-ephemeral
make integration-test-ephemeral
make verify-ephemeral
make rm-ephemeral
make up-prod
make verify-prod
```

The existing prod stays running during build and ephemeral testing. The same
recorded images then run in `<project>-prod`, retaining its configuration and
volumes. Use `make down-prod` to stop it while preserving data; `make up-prod`
starts it again. Neither startup nor restart rebuilds or retests those images.
Before a first deployment or release change, `up-prod` requires the recorded
passes from `check`, `image-check`, `integration-test-ephemeral`, and
`verify-ephemeral`. A restart of the same recorded revision and images can reuse
the successful deployment record.

## 3. GHCR build → prod deploy

On the build host, with the intended source committed:

```sh
make setup
make check
make build
make image-check
make up-ephemeral
make integration-test-ephemeral
make verify-ephemeral
make rm-ephemeral
make publish
```

On the production host, download that published release, then use its prepared
checkout for the same production startup and verification as the local workflow:

```sh
make download-latest
make up-prod
make verify-prod
```

The host boundary adds publication and download, not a different deployment
path. The downloaded release records the same tested image identities and
revision. Its architecture must match the destination. The destination does not
rebuild, substitute tags, or repeat writable tests against production data.
Stopping and starting prod uses the same commands as workflow 2.

For either production workflow, a failed ephemeral test stops promotion; use
`make rm-ephemeral` for cleanup. A production migration failure stops startup and
does not imply database changes can be reversed. Remote orchestration belongs
to infra; these commands operate on their current host.

## 4. Database backup and recovery

On a host with backup storage and credentials configured, choose `prod` or
`dev` for `<env>`. Set
`DEV_COMPOSE_PROFILES=--profile backup` and a private `BACKUP_PASSWORD` in `deploy/.env.dev`.
Use `deploy/.env.dev.example` as the starting template, then run `make prepare-dev`
and `make setup` before `make up-dev`. React/Vite can use the Compose PostgreSQL
service independently by setting `DATABASE_URL` to its PostgreSQL URL.
Backup preparation sets `DATABASE_URL` only when missing. Django reads the
same setting. Run `make migrate` before backing up a fresh database. Any
existing SQLite file is preserved. Set `BACKUP_PUBLICATION_PATH` in
`deploy/.env.dev` to a directory separate from production. Both environments
copy snapshots from their working repositories to their configured host paths.
With development backups disabled, `make prepare-dev` fills an empty path
with `~/.local/share/<dev-project>/backups-publication`.

```sh
make backup-<env>
make snapshots-<env>
```

Development uses a Compose-managed working repository under its own project.
`make snapshots-dev` reads the host publication repository, including after
the development working volume has been removed.
Run `make snapshots-dev SELECT=newest ENV_FILE=.local/recovery.env` to
write recovery inputs for the newest development snapshot. The snapshot must
have a recorded release revision.
From a checkout with the restore command, source the recovery file and restore
the development database from that snapshot.

```sh
. .local/recovery.env
make restore-dev BACKUP_REPOSITORY=/publication BACKUP_SNAPSHOT="$BACKUP_SNAPSHOT" CONFIRM=restore-dev
```

If the selected revision predates `restore-dev`, switch to that revision
after the database restore and before starting the application.
For a snapshot whose revision has the restore target, `make recover-dev
CONFIRM=recover-dev` selects, restores, starts, and verifies it in one command.
Use `make deploy-dev` to set up, start, and verify the current checkout.
`make backup-dev` records the checkout's `HEAD` at capture time because the running
development app reloads source changes after `make up-dev`. The checkout can
have uncommitted changes, so the recorded commit may describe only part of the
source the app was running.
Development captures run through `make backup-dev` so every published snapshot
has checkout metadata. The scheduled backup worker runs in production.
`make rm-dev CONFIRM="containers volumes env sqlite legacy-backups published-backups caches"`
removes the entire development stack, checkout-local state, and configured
development publication repository. List only
the items you want to remove. `volumes` requires `containers` and includes
the Compose database and working backup repository. `env` removes the
default `deploy/.env.dev`. `sqlite`, `legacy-backups`, and `caches` remove
the checkout SQLite files, legacy backup artifacts, and generated dependency
caches respectively. Omit `published-backups` to keep the host repository.
Save the env file with any repository you keep for recovery. Custom env files
are preserved.

Run `make backup-prod` against the running production backup worker. It uses the
same release metadata and repository as a scheduled backup.

The configured backup worker periodically creates a backup and runs the same
restore test as `backup-test-prod` after each successful backup. It records
restore-test freshness for `monitor-check-prod`; monitoring does not perform the
restore. To run the test on demand:

```sh
make backup-test-prod
```

This tests database restorability without stopping application writers. It uses
resources on the existing database server and does not test application behavior
or recovery on a replacement host. Use the ephemeral recovery sequence below
for application-level validation.

Replace `SNAPSHOT_ID` below with an ID from that list. Use an application checkout
compatible with the chosen snapshot. First check recovery with disposable data:

```sh
make restore-ephemeral BACKUP_SNAPSHOT=SNAPSHOT_ID CONFIRM=restore-ephemeral
make up-ephemeral
make verify-ephemeral
make rm-ephemeral
```

For an intentional replacement of the application's database:

```sh
make restore-prod BACKUP_SNAPSHOT=SNAPSHOT_ID CONFIRM=restore-prod
make up-prod
make verify-prod
```

This is database recovery, not release recovery. Restoring a snapshot does not
select an application image or make migrations reversible.

## 5. Rollback after an update

On the deployment host, inspect the recorded update, then restore its previous
release and pre-migration snapshot without copying revision or snapshot IDs:

```sh
make history-prod
make rollback-prod CONFIRM=rollback-prod
```

Run `make verify-prod` separately to exercise the configured HTTPS endpoint.

Rollback uses automatically retained local release artifacts and the recorded
snapshot pair, not the latest published release or scheduled backup. For a
different recovery point, inspect `history-prod` and `snapshots-prod STORE=working`, then supply
both the full revision and compatible snapshot explicitly:

```sh
make rollback-prod CONFIRM=rollback-prod RELEASE_REVISION=REVISION BACKUP_SNAPSHOT=SNAPSHOT_ID
```

The selected release supplies matching deployment source and recorded images.
Restore stops application writers
and replaces the database with the selected snapshot, discarding subsequent
database writes. Startup uses the normal migration workflow for that revision.
Configuration and volumes retain their identity. This is an explicit database
recovery, not a reversal of migrations. If the current schema and data are known
to be compatible with the previous release, first run `git switch --detach REVISION`,
then `make download`, `make image-check`, `make up-prod`, and
`make verify-prod` for an application-only rollback.

### Retrying after an uncertain deployment

Run `make history-prod` and find the newest entry for the affected Compose
project. If it records both `previous.revision` and `snapshot`, use that pair
as the pre-migration recovery point. If either field is missing, check whether
`make backup-prod` succeeded before the failed attempt. Run `make snapshots-prod STORE=working`
to list existing snapshots and confirm which release was running when the
chosen snapshot was taken. A backup taken now captures the current database.

For a normal retry, check out the desired revision with its prepared images
and manifest, then run `make up-prod`. With backups enabled, it takes a fresh
snapshot before running migrations and stops if that backup fails. The fresh
snapshot captures the database as it stands now. Any earlier recovery point
remains in history.

`make restore-prod BACKUP_SNAPSHOT=SNAPSHOT_ID CONFIRM=restore-prod` selects
the snapshot for an intentional database replacement. It leaves the release
checkout and deployment history as they were. The `rollback-prod` workflow
above describes the planned command for applying the revision and snapshot
together.

## 6. Disaster recovery on a new host

Infra prepares the replacement host with Docker, Make, a deployment checkout,
the original logical deployment identity, configuration and credentials, backup
repository access and decryption keys, and registry access. The matching release
artifacts must be retained off-host, including locally built releases. Restore
any application-specific non-database persistent data through its own procedure.
Keep traffic and writers on the old host fenced off before cutover.

Point `BACKUP_PUBLICATION_PATH` at the recovered Restic repository and supply
its original password. Keep the working repository in its Docker volume.
`make snapshots-prod` lists the snapshots in the configured publication repository.

Recover the newest backup using its recorded Git revision.
Start from a clean checkout with the recovery target.

```sh
make recover-prod CONFIRM=recover-prod
```

The command writes `.local/recovery.env`, checks out the recorded revision,
finds or downloads a verified release of that revision for the recovery host,
restores the database from publication storage, then starts and verifies prod.
`make deploy-prod` runs the download,
image check, startup, and verification for the current checkout.

Snapshot discovery requires neither the lost host nor its deployment history.
Missing release metadata or unavailable matching artifacts stop recovery rather
than selecting an older backup, rebuilding, or guessing a compatible revision.
Restore invokes the normal service-scoped lifecycle commands to stop writers and
start the database (`down-prod-<writer>` and `up-prod-db` for the dummy project).
Database-only startup does not migrate or start the application; `up-prod`
follows only after successful restore. Infra directs traffic to
the replacement after verification. Database writes after the selected snapshot
are not recovered by this workflow.

### Production cleanup

`make rm-prod CONFIRM="containers release-records env"` removes the production
containers, local release records, and default `deploy/.env.prod`. It
preserves custom env files, the database, and backup repositories. Omit
`env` to keep the default configuration for the next startup or recovery.

Add `volumes` to also remove the Compose volumes, including the database and
working backup repository. Add `published-backups` to remove the entire Restic
repository at `BACKUP_PUBLICATION_PATH` in the production env file. Use this
only for a publication repository dedicated to this project. Either item
requires `containers` in the list.

## Service-level operations

Examples using the dummy project's Compose service names, run independently:

```sh
make restart-prod-backend
make logs-prod-backend
make logs-prod-backup
make down-prod-backup
make up-prod-backup
```

The backup service uses the same selectors as the other services. All examples
operate within `<project>-prod`.

## Operational monitoring

With monitoring configuration and notification destinations configured, explicitly
run a single monitoring pass:

```sh
make monitor-check-prod
```

## Configuration inspection

To inspect the desired configuration before deployment:

```sh
make config-prod
```

Use the generated private JSON file to review service images, mounts, and project
identity. It is inspection output, not another configuration input to maintain.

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
the dev env file. Preparation records `COMPOSE_PROJECT_NAME`,
`APPLICATION_SOURCE`, and `DEPLOYMENT_STATE_PATH` in the environment file.

After upgrading an existing production checkout, run `make prepare-prod` before
other release commands to update the private env file for the shared Make and
Compose configuration.

This command uses scaffold templates and tenant extensions for private inputs:
project identity, ports/ingress, application/database secrets, and backup
storage/keys when enabled. Supply required external credentials and ingress
inputs, then rerun preparation to validate them. Production also needs durable
`DEPLOYMENT_STATE_DIR` storage. Set this host path in the private env file to
override the default (`$XDG_STATE_HOME/dev-scaffold` or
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

`deploy/.env.dev` declares the development `HTTP_PORT` for startup and
verification. `APP_HOST` is shared in `deploy/.env.common` and may be overridden
in the private dev file. `verify-dev` derives its URL from these inputs.
Preparation fills missing verification inputs from the environment template.
Set `HTTP_PORT` in each environment and `HTTPS_PORT` in prod to match the existing bindings.
`verify-prod` with standalone TLS also requires `HTTPS_CA` to point to the
certificate used to verify that local endpoint.
For a host proxy listening on loopback with a private CA, set
`HOST_INGRESS_HOST` to the certificate hostname and `HTTPS_CA=~/local-ca.crt`
in `deploy/.env.prod`. Run `make verify-prod`. The HTTPS probe connects to
127.0.0.1 on port 443 using that hostname for TLS and HTTP. Leave `HTTPS_CA`
empty for public DNS and system trust with host ingress.
`verify-prod` checks the admin redirects and the local HTTP origin. With host
ingress it checks that the origin requires the forwarded HTTPS scheme. With
standalone TLS it checks the HTTPS redirect and secure CSRF cookie.
`prepare-ephemeral` writes its disposable verification settings.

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
make prepare-ephemeral
make up-ephemeral
make integration-test-ephemeral
make verify-ephemeral
make rm-ephemeral CONFIRM="containers volumes deployment-state backups"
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
make prepare-ephemeral
make up-ephemeral
make integration-test-ephemeral
make verify-ephemeral
make rm-ephemeral CONFIRM="containers volumes deployment-state backups"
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
`make rm-ephemeral CONFIRM="containers volumes deployment-state backups"` for cleanup. A production migration failure stops startup and
does not imply database changes can be reversed. Remote orchestration belongs
to infra; these commands operate on their current host.

## 4. Database backup and recovery

On a host with backup storage and credentials configured, choose `prod` or
`dev` for `<env>`. Set
`DEV_COMPOSE_PROFILES=--profile backup` and a private `BACKUP_PASSWORD` in `deploy/.env.dev`.
Use `deploy/.env.dev.example` as the starting template, then run `make prepare-dev`
and `make setup` before `make up-dev`.
Remove any `DATABASE_URL` assignment, even if empty, from prepared files and
`backend/.env`. For React/Vite development, choose exactly one of the following
in `deploy/.env.dev`.

- Set `POSTGRES_HOST=db` for the local PostgreSQL service. Backups and the
  server-rendered profile require PostgreSQL.
- Set `SQLITE_PATH=db.sqlite3` to keep the original SQLite file, or use another
  relative path such as `SQLITE_PATH=cases/demo.sqlite3` under `backend/src/app`.
  Use an existing directory and a `.db`, `.sqlite` or `.sqlite3` extension. Disable the backup profile.

After switching, run `make prepare-dev` and `make up-dev` to recreate the application
with the new settings. Switching leaves the previous database in place.
`make rm-dev CONFIRM=sqlite` removes the selected file and its journal files.
Stop the application before deleting its active database.

Django reads `POSTGRES_DB`, `POSTGRES_USER` and `POSTGRES_PASSWORD` directly.
Run `make migrate-dev` to apply migrations. With backups enabled this takes a
snapshot first. Set `BACKUP_PUBLICATION_PATH` in
`deploy/.env.dev` to a directory separate from production. Both environments
copy snapshots from their working repositories to their configured host paths.
With development backups disabled, `make prepare-dev` fills an empty path
with `~/.local/share/<dev-project>/backups-publication`.

```sh
make backup-<env>
make snapshots-<env>
```

`backup-<env>` uses prepared configuration and local images. It skips capture
when backups are disabled. Run `make prepare-<env>` before capturing backups.

Development uses a Compose-managed working repository under its own project.
`make backup-dev` records the checkout's `HEAD` at capture time because the running
development app reloads source changes after `make up-dev`. The checkout can
have uncommitted changes, so the recorded commit may describe only part of the
source the app was running.
Recorded-image backups use the running application's revision and image ID.
With backups enabled, every startup that runs migrations and every standalone
migration takes a snapshot first. Capture failure stops migration. The worker
can identify the outgoing database when the last successful deployment and
the worker's recorded release agree, even if the backend has stopped. During
an uncertain deployment or when the release cannot be identified, the snapshot
is listed as `unknown`. It remains available for explicit restore. Scheduled
captures pause during migration and restore until startup verifies the application.
Run `make up-<env>` after restoring the matching release.
`make rm-dev CONFIRM="containers volumes env sqlite legacy-backups caches deployment-state release-records backups"`
removes the entire development stack and its checkout-local state. List only
the items you want to remove. `volumes` requires `containers` and includes
the Compose database and working backup repository. `env` removes the
default `deploy/.env.dev`. `sqlite`, `legacy-backups`, and `caches` remove
the checkout SQLite files, legacy backup artifacts, and generated dependency
caches respectively. `rm-dev` and `rm-ephemeral` accept `backups`. This clears the configured
host working and publication repositories. Omit `backups` to keep them.
`deployment-state`
removes the selected environment's deployment history and retained releases;
`release-records` removes generated release manifests and validation evidence
shared across environments. Save the env file with any dev repository you keep for
recovery. Custom env files are preserved.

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
make prepare-ephemeral
make restore-ephemeral BACKUP_SNAPSHOT=SNAPSHOT_ID CONFIRM=restore-ephemeral
make up-ephemeral
make verify-ephemeral
make rm-ephemeral CONFIRM="containers volumes deployment-state backups"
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

On the deployment host, inspect deployment history. Rollback selects the most
recent retained pre-migration snapshot paired with a verified previous release:

```sh
make history-prod
make rollback-prod CONFIRM=rollback-prod
```

Use `make rollback-dev CONFIRM=rollback-dev` or
`make rollback-ephemeral CONFIRM=rollback-ephemeral` for the corresponding
environment. Each target requires a clean checkout and a recorded pair from
a revision change with backups enabled. Rollback runs `verify-<env>` after
the database restore and application deployment succeed.

Rollback shows the selected snapshot ID, revision, UTC capture time and age.
If newer snapshots have unknown release identity, it lists their IDs and times
and stops before switching revisions or stopping writers. Run `make snapshots-prod`
to review the alternatives. To proceed with the verified pair, rerun the printed
command with both IDs. An unknown snapshot requires an explicit
`make restore-prod CONFIRM=restore-prod BACKUP_SNAPSHOT=SNAPSHOT_ID` and an
operator-selected compatible application revision.

Production and ephemeral rollback check retained release artifacts and image
identities. Development runs `make setup` at the previous Git revision. Commit
source changes before migration because Git cannot recover uncommitted edits.
For a different recorded pair, supply both full IDs:

```sh
make rollback-prod CONFIRM=rollback-prod RELEASE_REVISION=REVISION BACKUP_SNAPSHOT=SNAPSHOT_ID
```

Restore stops application writers and replaces the database with the selected
snapshot, discarding subsequent
database writes. Startup uses the normal migration workflow for that revision.
Configuration and volumes retain their identity. This is an explicit database
recovery, not a reversal of migrations. If the current schema and data are known
to be compatible with the previous release, first run `git switch --detach REVISION`,
then `make download`, `make image-check`, `make up-prod`, and
`make verify-prod` for an application-only rollback.

### Retrying after an uncertain deployment

After a failed startup, inspect `make history-<env>` and check for partial
migration changes before retrying. First startup and retries follow the same
capture rule. A retry snapshot records the current database and does not
replace the last verified rollback pair when its release is unknown.

Run `make history-prod` and find the newest entry for the affected Compose
project. If it records both `previous.revision` and `snapshot`, use that pair
as the pre-migration recovery point. If either field is missing, check whether
`make backup-prod` succeeded before the failed attempt. Run `make snapshots-prod`
to list existing snapshots and confirm which release was running when the
chosen snapshot was taken. A backup taken now captures the current database.

For a retry after an earlier deployment, check out the desired revision with
its prepared images and manifest, then run `make up-prod`. With backups enabled, it takes a fresh
snapshot before running migrations and stops if that backup fails. The fresh
snapshot captures the database as it stands now. Any earlier recovery point
remains in history.

`make restore-prod BACKUP_SNAPSHOT=SNAPSHOT_ID CONFIRM=restore-prod` selects
the snapshot for an intentional database replacement. It leaves the release
checkout and deployment history as they were. Use `rollback-prod` above to
apply the revision and snapshot together.

## 6. Disaster recovery on a new host

Infra prepares the replacement host with Docker, Make, a deployment checkout,
the original logical deployment identity, configuration and credentials, backup
repository access and decryption keys, and registry access. The matching release
artifacts must be retained off-host, including locally built releases. Restore
any application-specific non-database persistent data through its own procedure.
Keep traffic and writers on the old host fenced off before cutover.

From a clean checkout on the prepared replacement host, run:

```sh
make recover-prod CONFIRM=recover-prod
```

Use `make recover-dev CONFIRM=recover-dev` or
`make recover-ephemeral CONFIRM=recover-ephemeral` for the corresponding
prepared environment. Recovery switches the checkout to the snapshot revision,
checks startup prerequisites, replaces the database, starts services and verifies
the application. Development runs `make setup` for the checkout. Production and
ephemeral recovery download and check the recorded images. A failure stops the
sequence and leaves the checkout at the revision reached.

To run the production steps individually, select the newest backup once and use its recorded revision, not the latest
published release. Snapshot listing builds the checkout's backup tool image
without requiring a release manifest. Run in order, stopping at the first failure:

```sh
make snapshots-prod SELECT=newest ENV_FILE=.local/recovery.env
. .local/recovery.env
git switch --detach "$RELEASE_REVISION"
make download
make image-check
make .check-up-prod
make restore-prod BACKUP_SNAPSHOT="$BACKUP_SNAPSHOT" CONFIRM=restore-prod
make up-prod
make verify-prod
```

Snapshot discovery requires neither the lost host nor its deployment history.
Missing release metadata or unavailable matching artifacts stop recovery rather
than selecting an older backup, rebuilding, or guessing a compatible revision.
Restore invokes the normal service-scoped lifecycle commands to stop writers and
start the database (`down-prod-<writer>` and `up-prod-db` for the dummy project).
Database-only startup does not migrate or start the application; `up-prod`
follows only after successful restore. Infra directs traffic to
the replacement after verification. Database writes after the selected snapshot
are not recovered by this workflow.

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

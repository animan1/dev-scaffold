# Makefile environment carve-outs

The [command contract](makefile-design.md) applies across environments. Share
implementation and tests for shared behavior. Parameterize the environment in
those tests and use separate assertions for the differences below. Add a carve-out
only after agreement. Exercise workflows in dev by default. Use recorded release
validation when the behavior requires immutable images, release evidence, or
another production-only input.

## Development and production

| Carve-out | What we gain | Pitfalls |
| --- | --- | --- |
| Application source. Dev runs the live checkout, including uncommitted edits. Prod runs recorded immutable images for the current committed revision. | Fast feedback in dev and a reproducible revision in prod. | A successful dev run can depend on changes absent from the release. Packaging or image startup can fail independently. |
| Startup. Dev uses the development toolchain and Compose services. Prod requires recorded validation before first deployment or a release change and can reuse the record on a same-release restart. | Routine dev restarts stay quick. Prod gets a promotion gate and can restart from local release inputs. | Dev startup cannot expose missing release evidence. A same-release restart does not refresh validation. |
| Ingress. Dev smoke uses local HTTP. Prod verifies HTTPS with either host or application TLS termination. | Dev needs no local certificate setup. Prod verifies the protocol users actually use. | Dev smoke cannot catch certificate trust, redirect, or secure-cookie problems. |
| Database. Dev can use SQLite where supported or Compose PostgreSQL. Prod uses PostgreSQL. PostgreSQL selection is independent of backups. | A lightweight dev setup remains available, with PostgreSQL available for parity checks. | SQLite can hide PostgreSQL-specific migration, constraint, or concurrency problems. |
| Backup availability. Dev opts in. Prod enables backups by default. Each uses its own repository and publication path. | A normal dev session avoids backup setup and writes. Prod starts with backups available. | Dev can accumulate data with no recovery point and ordinary dev exercises skip backup and restore behavior. |
| Backup revision. Dev reads Git `HEAD` at capture time. Prod records the database-compatible running release and immutable image identity. | Dev metadata follows source edits after startup. Prod identifies the deployed runtime for recovery. | A dev snapshot taken after uncommitted migration changes can describe a schema that the recorded commit cannot reproduce. |
| Release history. Dev source iteration creates no production promotion records or rollback points. Prod records the previous release and pre-migration snapshot before a release-changing migration. | Dev iteration stays lightweight. Prod retains a specific recovery point across a failed update. | Dev cannot exercise history-based rollback. A dev restore needs a separately chosen revision and snapshot. |
| Cleanup selections. The full dev list includes volumes and checkout-local artifacts. The suggested prod list includes containers, release records, and the default env file. Prod volumes require explicit selection. | Dev supports a clean reset. Routine prod cleanup preserves the Compose database and working backups. | Copying the full dev list deletes local data. Copying the suggested prod list leaves volumes behind, so a subsequent startup can reuse old data. |

Environment-specific project names, env files, ports, credentials, and backup
locations are inputs to the same commands. Backup publication, storage
preparation, restore, teardown, and cleanup confirmation follow the same
contracts when applicable.

## Ephemeral release validation

| Carve-out | What we gain | Pitfalls |
| --- | --- | --- |
| Disposable project. Run recorded production images with separate configuration, credentials, and data. Integration tests may write to it. `rm-ephemeral` removes its volumes. | Exercise the release with writable tests while the running dev and prod stacks keep their data. | Disposable fixtures can miss data-dependent migration failures. A failed cleanup can leave resources or ports occupied. |
| Local ingress. Exercise production ingress behavior using local ports and test inputs without shared host ingress or public DNS. | Run the same release checks on a laptop and in CI. | Production DNS, proxy routing, and certificate trust still need verification on the deployment host. |
| Promotion evidence. Record ephemeral validation for production promotion without changing the running dev or prod project. | The deployment gate can reuse checks on the recorded images. | Passing validation does not establish that the destination's private configuration or persistent data will work. |

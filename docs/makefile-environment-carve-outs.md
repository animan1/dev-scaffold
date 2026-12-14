# Makefile environment carve-outs

The [command contract](makefile-design.md) applies across environments. Share
implementation and tests for shared behavior. Parameterize the environment in
those tests and use separate assertions for the differences below. Add a carve-out
only after agreement. Exercise workflows in dev by default. Use recorded release
validation when the behavior requires immutable images, release evidence, or
another production-only input.

Ephemeral uses prod's recorded images and verification contract with disposable
Compose resources. It produces the evidence that the prod release gate consumes.

## Development and production

| Carve-out | What we gain | Pitfalls |
| --- | --- | --- |
| Application source. Dev runs the live checkout, including uncommitted edits, and records `HEAD` at backup time. Prod runs recorded immutable images for the current committed revision and records the running release revision and image identity in its backups. | Fast feedback in dev and a reproducible revision in prod. | A successful dev run can depend on changes absent from the release. A dev backup taken after uncommitted migration changes can describe a schema its recorded commit cannot reproduce. |
| Release validation. `up-prod` requires recorded validation for a first deployment or a release change. A same-release restart can reuse the successful deployment record. | Production promotion requires evidence for the exact release, and restarting it needs no new validation run. | Dev startup cannot expose missing release evidence. A same-release restart does not refresh that evidence. |
| Ingress. Dev smoke uses local HTTP. Prod verifies HTTPS with either host or application TLS termination. | Dev needs no local certificate setup. Prod verifies the protocol users actually use. | Dev smoke cannot catch certificate trust, redirect, or secure-cookie problems. |
| Database. Dev can use SQLite where supported or Compose PostgreSQL. Prod uses PostgreSQL. PostgreSQL selection is independent of backups. | A lightweight dev setup remains available, with PostgreSQL available for parity checks. | SQLite can hide PostgreSQL-specific migration, constraint, or concurrency problems. |
| Cleanup selections. The full dev list includes volumes and checkout-local artifacts. The suggested prod list includes containers, release records, and the default env file. Prod volumes require explicit selection. | Dev supports a clean reset. Routine prod cleanup preserves the Compose database and working backups. | Copying the full dev list deletes local data. Copying the suggested prod list leaves volumes behind, so a subsequent startup can reuse old data. |

Environment-specific project names, env files, ports, credentials, and backup
locations are inputs to the same commands. Both environments skip backups when disabled. Backup publication, storage
preparation, restore, teardown, and cleanup confirmation follow the same
contracts when applicable.

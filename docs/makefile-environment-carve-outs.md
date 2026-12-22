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
| Application source. Dev runs the live checkout, including uncommitted edits. Prod runs recorded immutable images for the current committed revision. | Fast feedback in dev and a reproducible revision in prod. | A successful dev run can depend on changes absent from the release. Packaging or image startup can fail independently. |
| Release validation. Preparation sets `REQUIRE_RELEASE_VALIDATION=1` for prod and `0` for dev and ephemeral. `up-prod` requires recorded validation for a first deployment or a release change. A same-release restart can reuse the successful deployment record. | Production promotion requires evidence for the exact release, and restarting it needs no new validation run. | Dev startup cannot expose missing release evidence. Ephemeral startup must precede release validation. A same-release restart does not refresh that evidence. |
| Ingress. Dev smoke uses local HTTP. Prod verifies HTTPS with either host or application TLS termination. | Dev needs no local certificate setup. Prod verifies the protocol users actually use. | Dev smoke cannot catch certificate trust, redirect, or secure-cookie problems. |
| Integration writes. Dev and ephemeral run the database write/read probe in a rolled-back transaction. Prod uses read-only verification. | Exercise database access without committing integration records or running write tests against production. | The production verification contract does not include application-data writes. |
| Database. Dev can use SQLite where supported or Compose PostgreSQL. Prod uses PostgreSQL. PostgreSQL selection is independent of backups. | A lightweight dev setup remains available, with PostgreSQL available for parity checks. | SQLite can hide PostgreSQL-specific migration, constraint, or concurrency problems. |
| Backup revision. Dev reads Git `HEAD` at capture time. Prod records the database-compatible running release and immutable image identity. | Dev metadata follows source edits after startup. Prod identifies the deployed runtime for recovery. | A dev snapshot taken after uncommitted migration changes can describe a schema that the recorded commit cannot reproduce. |
| Cleanup selections. All environments accept the same explicit selections. The suggested prod list includes containers, deployment state, and release records. Prod volumes require explicit selection. Ephemeral CI removes containers, volumes, and deployment state while preserving shared release records. | Dev supports a clean reset. Routine prod cleanup preserves the Compose database and working backups. | Selecting volumes deletes Compose-managed data. Omitting volumes leaves them behind, so a subsequent startup can reuse old data. |

Environment-specific project names, env files, ports, credentials, and backup
locations are inputs to the same commands. Both environments skip backups when disabled. Backup publication, storage
preparation, restore, teardown, and cleanup confirmation follow the same
contracts when applicable.

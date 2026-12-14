# Makefile environment carve-outs

The [command contract](makefile-design.md) applies across environments. Share
implementation and tests for shared behavior. Parameterize the environment in
those tests and use separate assertions for the differences below. Add a carve-out
only after agreement. Exercise workflows in dev by default. Use recorded release
validation when the behavior requires immutable images, release evidence, or
another production-only input.

## Development and production

| Area | Development | Production |
| --- | --- | --- |
| Application source | Run the live checkout, including uncommitted changes, so edits can take effect during development. | Deploy recorded immutable images for the current committed revision. Building those images requires a clean checkout. |
| Startup | Use the development toolchain and Compose services. | Require release validation before first deployment or a release change. A same-release restart can reuse the successful deployment record. |
| Ingress | Use local HTTP for development smoke checks. | Verify HTTPS whether the host or the application stack terminates TLS. Host ingress is optional. |
| Database | Allow SQLite where supported or Compose PostgreSQL. PostgreSQL selection is independent of backups. | Use the production PostgreSQL service. |
| Backup availability | Backups are opt-in. When enabled, use the development project's own working repository and a separate configured publication path. | Backups are enabled by default and use the production project's own working repository and configured publication path. |
| Backup revision | Read Git `HEAD` at backup time because the app reloads source after startup. A dirty checkout can contain changes beyond that commit. | Record the database-compatible revision of the running release and its immutable image identity. |
| Release history | Source iteration does not create production promotion records or rollback points. | Before a release-changing migration, record the previous release and its pre-migration snapshot. |
| Cleanup selections | The full cleanup list includes development volumes and checkout-local SQLite, caches, and legacy backup artifacts. | The suggested list covers containers, release records, and the default env file. Deleting Compose volumes requires explicit selection. |

Environment-specific project names, env files, ports, credentials, and backup
locations are inputs to the same commands. Backup publication, storage
preparation, restore, teardown, and cleanup confirmation follow the same
contracts when applicable.

## Ephemeral release validation

- Run the recorded production images in a separate Compose project with
  disposable configuration, credentials, and data. Integration tests can write
  to this data, and `rm-ephemeral` removes the disposable volumes.
- Exercise the production ingress behavior using local ports and test inputs,
  without relying on shared host ingress or public DNS.
- Record validation for production promotion while leaving the running dev and
  prod projects alone.

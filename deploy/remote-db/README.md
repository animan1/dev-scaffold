# Remote PostgreSQL over SSH

The deployment running PostgreSQL owns migrations, backups and restores.
The client runs application code against that same database. Application writes
affect live data. Use a client role with only the application permissions it
needs and deploy compatible schema changes on the database host first.

## Database host (DigitalOcean)

Use the existing production checkout, project name, database volume and release
on the SSH server. In its private `deploy/.env.prod`, set:

```dotenv
REMOTE_DB_TUNNEL=0
POSTGRES_LOOPBACK_PORT=15432
```

Run `make prepare-prod`, then `make up-prod-db` and `make ps-prod`.
Schedule this for a maintenance window because changing the port mapping can
recreate the database container and interrupt connections. Check the database
row for `127.0.0.1:15432->5432/tcp`. A bare `5432/tcp` does not give the
host's SSH server a loopback destination. Keep the same project and volume.

Authorize the client's public key for TCP forwarding to `127.0.0.1:15432` on
this server. Verify the server host key independently and record it in the
client's SSH known-hosts file. PostgreSQL needs no public port or public
firewall rule. The SSH server connects to its own loopback address.

## Application client

In the client's private `deploy/.env.prod`, set `REMOTE_DB_TUNNEL=1` and remove
any `POSTGRES_LOOPBACK_PORT` entry. Leave `deploy/.env.dev` at
`REMOTE_DB_TUNNEL=0` to keep development local.

1. Set `POSTGRES_USER`, `POSTGRES_PASSWORD` and `POSTGRES_DB` for the remote
   application role and database. Replace any locally generated credentials.
   Remove any `DATABASE_URL` line, including empty assignments. Compose sets
   `POSTGRES_HOST` and Django reads the same three fields as a local deployment.
2. Run `make prepare-prod`. Supply the SSH hostname without a URL scheme and
   the SSH username. Accept the suggested OpenSSH files when appropriate or
   enter readable paths. The identity is the private key. The separate
   known-hosts file contains the verified server key. Unattended preparation
   requires the four `REMOTE_DB_SSH_*` inputs shown in
   [the production example](../.env.prod.example).
3. Run `make build-remote-db` on the client and save the printed
   `sha256:…` as `REMOTE_DB_IMAGE` in the private file. A preloaded image
   pinned by repository digest also works. Preparation can precede this step.
4. With the application release manifest and images available, run
   `make up-prod`, then `make ps-prod` and `make logs-prod`. The application
   and monitor share one tunnel. Startup waits for PostgreSQL through SSH.
   Use `make down-prod` to stop the client.

The default SSH port is 22. For a different server loopback port, match
`REMOTE_DB_PORT` on the client to `POSTGRES_LOOPBACK_PORT` on the server.
For development, use `deploy/.env.dev`, `make prepare-dev`, `make setup`
and `make up-dev`. Setup builds the development tunnel image.

## Maintenance

Run `make migrate-prod`, `make backup-prod` and restore, recovery and rollback
commands on the database host. Tunnel clients reject these operations.
Client startup skips migrations and pre-migration snapshots and excludes the
local database and backup worker even when the common backup profile is enabled.
The tunnel readiness check does not validate the application password or schema.
Use a database role that also enforces these restrictions for direct SQL and
custom management commands.

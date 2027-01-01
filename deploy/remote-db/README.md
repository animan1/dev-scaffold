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

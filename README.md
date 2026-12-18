# Dev Scaffold

General-purpose Django + React + Docker + VS Code scaffold. Fork to start new projects.

The committed `deploy/.env.common` switch selects a project's active profile
without copying or deleting files. Keeping inactive profile implementations
tracked allows derived projects to merge later scaffold improvements normally.
Projects that render HTML in Django can select the optional
[server-rendered Django profile](profiles/server-rendered-django/README.md),
which uses PostgreSQL and the same full-Docker Make contract in development and
CI without activating the React/Vite toolchain.

For an existing repository, follow the provenance-preserving
[initial adoption guide](docs/adopting-into-an-existing-repository.md) before
application work. Once a project contains real code, use the separate
[established-project upgrade guide](docs/upgrading-an-established-project.md).

## Features

- **Backend**: Django with type hints, Ruff formatting and linting, MyPy type checking, pytest, and coverage enforcement.
- **Frontend**: React (Vite + pnpm) with ESLint, Prettier, and TypeScript.
- **Dev Experience**:
  - Unified `Makefile` with common targets (`verify-dev`, `check`, `test`, `up-dev`, `down-dev`, etc.)
  - Pre-commit hooks (Ruff, ESLint, Prettier, end-of-file fixes).
  - VS Code integration via workspace settings.
  - `.editorconfig` for consistent formatting across tools/editors.
- **Deployment**:
  - Dockerized backend and frontend.
  - Multi-stage Nginx image builds and serves the frontend.
  - Docker Compose setups for dev and prod.
  - HTTPS with self-signed certs for local prod-like testing.
- **CI**:
  - Uses Make targets for reproducibility.
  - Separate jobs for backend (lint, typecheck, test, coverage) and frontend (lint, typecheck, build).
  - Smoke tests run against containers to validate API, static, and frontend.

## Quickstart

Compose projects default to `<project>-dev` for development, `<project>-prod`
for production (including `deploy-release`), and `<project>-ephemeral` for release
testing. `PROJECT_NAME` defaults to the checkout directory name. Each environment
sets its own Compose project explicitly; a global `COMPOSE_PROJECT_NAME` does not
select the environment.

Existing installations: changing a project name does **not** migrate its volumes.
Keep the existing production identity with
`PROD_COMPOSE_PROJECT=<existing-project>` on production commands.
Use `DEV_COMPOSE_PROJECT` for an existing development identity and
`EPHEMERAL_COMPOSE_PROJECT` for release-test coordination. Do not give dev,
prod and release testing the same project name. Preserve the original private
configuration and volumes when planning any later namespace migration.

### Docker Dev

`make setup` prepares the selected profile's Docker development dependencies from
committed lockfiles without starting the application or installing Git hooks.
Run `make hooks` to install a pre-commit hook that runs `make check` in the
current Git worktree.
On a clean checkout, a successful `make check` records source validation under
`.local/checks/<profile>/<revision>.json`.

```bash
make setup     # prepare dependencies without starting services
make hooks     # install Git hooks explicitly
make up-dev        # start backend + nginx (proxying API, static, and frontend)
make verify-dev # run API, static, and FE smokes
make down-dev      # stop stack while preserving development volumes
```

To deliberately remove development volumes and dependency caches, run
`make rm-dev CONFIRM="containers volumes caches"`. For React this also removes generated coverage
reports. Run `make setup` to recreate the dependencies.

### Docker Prod (local)

`make prepare-prod` creates owner-only app/database configuration when missing and
validates it on every invocation. Existing values are preserved; incomplete or
inconsistent inputs must be corrected in the private file before continuing.
Use `PROD_ENV_FILE=<path>` to select another private configuration file.
With host ingress, preparation checks loopback TCP publication, hostname syntax,
and HTTPS CSRF origins. An explicitly supplied `HOST_INGRESS_HOST` must be accepted
by `DJANGO_ALLOWED_HOSTS`; otherwise the allowed-host list is the declaration.
Cross-origin CSRF clients are supported. Host certificates and live routing are
owned by ingress and are not probed during preparation.
Host ingress owns TLS by default (`HOST_INGRESS=1`). For direct TLS on a laptop,
choose `HOST_INGRESS=0` and `LOCAL_TLS=1` when `make prepare-prod` prompts.
The command saves both settings in `deploy/.env.prod`.

```bash
make prepare-prod
make build     # build once and record this commit's images
make prepare-ephemeral
make up-ephemeral
make rm-ephemeral
make up-prod     # start from the recorded images already on this host
make verify-prod # verify TLS, health, static, and homepage
make down-prod   # stop stack
```

For server-rendered Django, Compose provides the TLS proxy in this mode.
By default, `http://127.0.0.1:18080` redirects to `https://127.0.0.1:18443`.
`verify-prod` verifies the certificate using `deploy/nginx/certs/server.crt`.
The ephemeral release checks use the same proxy with disposable TLS inputs
and separate loopback ports (HTTP 18082 and HTTPS 18445 by default).

### Immutable releases

Local builds and registry releases use the same recorded-image deployment path.
`up-prod` uses production inputs; `up-ephemeral` uses test inputs and the selected
`HOST_INGRESS` mode. `verify-ephemeral` checks the loopback HTTP origin in host
ingress mode and checks local HTTPS with `HOST_INGRESS=0`.
`make build` prepares pinned runtime dependencies alongside the application
images. Both startup commands require those images locally before starting
services.

CI reads the committed scaffold selector and waits for that profile's
verification. A skipped inactive-profile job does not suppress the release.
Both profiles publish `-backend` and `-web`, plus `-backup` when backups are
enabled. Packages are tagged with the full commit SHA. Each profile supplies
its own build and production topology:

- `react-vite` keeps the existing Django backend plus built React/Vite Nginx
  image and release Compose path unchanged.
- `server-rendered-django` builds a non-root Gunicorn image and a non-root,
  application-owned Nginx image. Nginx proxies Django, serves collected static
  files, and serves uploaded media from a persistent volume mounted read-only.

CI verifies and smoke-tests the exact selected images before pushing them to
the repository's GHCR namespace. A successful `main` run publishes an ordinary
workflow artifact containing validation evidence, digest-pinned
image references, release identity metadata, and an SPDX JSON SBOM for each image.
When GitHub artifact attestations are available, the workflow also signs each SBOM and attaches the
attestation to the corresponding image digest in GHCR. Public repositories
enable attestations automatically. Private and internal repositories use the
fallback by default, regardless of whether a user or organization owns them;
they do not need to become public or move to an organization.

GitHub Enterprise Cloud can provide artifact attestations to eligible private
and internal repositories, but that plan capability cannot be inferred
reliably from repository visibility or owner type. After confirming support,
an organization-owned repository can set the Actions variable
`ENABLE_NONPUBLIC_ATTESTATIONS` to the exact value `true` to opt in. The opt-in
does not enable attestations for user-owned private repositories. Leave it
unset or set it to `false` everywhere else.

The private-repository fallback preserves exact digest selection and both
downloadable SBOMs, but it provides a reduced provenance guarantee: the SBOMs
are not cryptographically bound by GitHub to the repository and workflow that
produced them. Consumers must instead trust access to the Actions run and its
retained release artifact, and independently confirm that the manifest's image
digests match GHCR. The public health endpoint reports release identity so
deployment automation can compare environments without application-data
access.

Download that run's `release-<sha>` artifact onto the host. Keep the project's
production configuration in `deploy/.env.prod`, then deploy without building:

```bash
make deploy-release COMPOSE='$(COMPOSE_PROD)' RELEASE_FILE=/path/to/release-<sha>.env
```

The same workflow can run on a development laptop using production images.
`make build RELEASE_PLATFORM=linux/arm64` builds both images and
records their verified content IDs in `RELEASE_FILE`, without publishing them.
Use the machine's destination platform. For this repository's existing laptop
dummy, use the actual production workflow without a second Compose project:

```bash
make prepare-prod HOST_INGRESS=0 LOCAL_TLS=1 PROD_COMPOSE_PROJECT=dev-scaffold
make build RELEASE_PLATFORM=linux/arm64
make release-bundle-config HOST_INGRESS=0 PROD_COMPOSE_PROJECT=dev-scaffold RELEASE_BIND_ADDRESS=127.0.0.1 HTTP_PORT=18080 HTTPS_PORT=18443 RELEASE_CONFIG_FILE=.tmp/private-release-compose.json
make deploy-release COMPOSE='$(COMPOSE_PROD)' HOST_INGRESS=0 PROD_COMPOSE_PROJECT=dev-scaffold RELEASE_BIND_ADDRESS=127.0.0.1 HTTP_PORT=18080 HTTPS_PORT=18443 RELEASE_PULL=true
make verify-prod HOST_INGRESS=0 PROD_COMPOSE_PROJECT=dev-scaffold
```

Run from the existing `dev-scaffold` checkout, with its private `deploy/.env.prod`
prepared for the laptop and `localhost` in its allowed hosts. The existing
backend/proxy are replaced by production images under the same project; this
is an intentional deployment, not ordinary development smoke. Existing
PostgreSQL volumes remain in place. The development SQLite file remains on
disk; switching to production PostgreSQL does not migrate SQLite data.
Port 18080 avoids the laptop's existing Cuplr listener on 8080 and redirects to
the same Nginx service's configured HTTPS listener (`HTTPS_PORT`). The browser
health URL includes that port (`/api/health` is not a route).
`make prepare-prod` with `HOST_INGRESS=0` and `LOCAL_TLS=1` saved in production
configuration creates or renews a self-signed certificate for
localhost and 127.0.0.1 without replacing the private env file. A browser needs
a one-time local certificate trust decision. The smoke command verifies the
certificate explicitly; it does not bypass TLS validation or supply a fake
forwarded-HTTPS header. Production defaults to host-owned TLS; install production
certificates in that ingress. To retain application-owned TLS, set
`HOST_INGRESS=0` and `LOCAL_TLS=0` in production configuration, install valid
application certificates, and run `make prepare-prod` to validate them.
These commands
leave the dummy running; do not use volume-deleting CI cleanup on it.
Downstream applications supply their own existing project name, private
configuration and ingress settings. `RELEASE_PULL=true` uses the local
images; the initialization, migrations and service startup are the same recipe
used for a registry release. `make up-dev` remains the development-server workflow.

`release-bundle-config` is machine-readable and can contain resolved credentials.
For a local review, pass `RELEASE_CONFIG_FILE=/absolute/private-compose.json` to
save it privately instead of displaying it. Keep that file out of version control.

For `server-rendered-django`, the `deploy-release` recipe depends on the
profile's explicit `initialize-release` operation. That operation pulls the
recorded digests, starts PostgreSQL and the recorded backend image with
`--no-build`, runs `migrate`, and runs `collectstatic --clear` to populate even
a fresh static volume. Deployment then starts the complete recorded image set.
The React profile retains its existing release recipe. The server-rendered
Compose project retains the PostgreSQL and uploaded-media volumes across
releases and rollbacks, and Nginx can continue serving static and media files
while Gunicorn is restarted. Registry login is host- and project-specific;
authenticate the host only to the GHCR packages belonging to that project.

Rollback is selection of an older retained manifest, not a rebuild:

```bash
make rollback-release COMPOSE='$(COMPOSE_PROD)' RELEASE_FILE=/path/to/previous-release.env
```

The monitoring package also includes the staged-release comparison proven in
Cuplr. Given staging and production review URLs, it derives each
`/api/healthz` endpoint, verifies the release metadata, waits for the configured
bake period, and returns a prioritized promotion action only when staging is
actually ahead. Optional CA-file settings support separately owned local TLS
boundaries without duplicating status URLs.

For repositories where attestations are enabled, verify a published image's
signed SBOM attestation against the repository that built it:

```bash
gh attestation verify oci://ghcr.io/<owner>/<repo>-backend@<digest> \
  --repo <owner>/<repo>
```

Set `PROD_COMPOSE_PROJECT` when a host runs multiple projects. Its default is
derived from the current repository directory so unrelated projects do not
share Compose resources.

### Optional separately owned host ingress

Production can expose an HTTP-only origin on a configurable loopback port for a
separately managed host ingress. The external proxy owns public TLS and routes a
hostname to that origin; the application does not bind a public port or mount a
certificate in this profile.

For `server-rendered-django`, that loopback origin is the application-owned
Nginx sidecar. The host proxy does hostname routing and TLS only. It receives no
application secrets, volume access, or Docker-socket access; static and media
delivery remain inside the application's Compose boundary.

`make prepare-prod` prompts for the loopback origin port assigned by infra
when `HTTP_PORT` is unset and saves it in `deploy/.env.prod`. For
unattended setup, supply `HTTP_PORT` or use the default of `18080`.
In existing production env files, rename `HOST_INGRESS_PORT` to `HTTP_PORT`
and keep the existing port number.
Use `HTTP_PORT` for the former `DEV_HTTP_PORT` and `RELEASE_HTTP_PORT` inputs as well.

```bash
make up-prod
make verify-prod HOST_INGRESS_HOST=app.example.com
make down-prod
```

`wait-prod` and `verify-prod` connect to `https://$(HOST_INGRESS_HOST)` on port 443
with normal certificate verification. Set `PROD_HTTPS_URL` for a custom HTTPS
endpoint or port.

Digest-pinned deployments use the same opt-in flag:

```bash
make deploy-release COMPOSE='$(COMPOSE_PROD)' HOST_INGRESS=1 HTTP_PORT=18080 \
  RELEASE_FILE=/path/to/release-<sha>.env
```

Configure the host ingress to route `app.example.com` to
`http://127.0.0.1:18080` and to replace the `Host`, `X-Forwarded-Proto`, and
`X-Forwarded-For` headers. Do not append client-supplied forwarding headers.
Add the public hostname to `DJANGO_ALLOWED_HOSTS`; HTTPS origins used for unsafe
requests must also be in `DJANGO_CSRF_TRUSTED_ORIGINS`. The loopback binding is
the trust boundary, so do not republish the origin port on a public interface.
In host ingress mode, `verify-ephemeral` supplies synthetic routing headers and does not require or
prescribe a particular ingress product.

The React/Vite profile's application Nginx renders
`deploy/nginx/default.host-ingress.conf` at container startup. `BACKEND_HOST`
defaults to the production Compose service name `backend`; an overlay may select
another service name without copying the template. Substitution is deliberately
restricted to `BACKEND_HOST`, preserving Nginx runtime variables such as `$host`
and `$remote_addr`. API and Django admin requests go to that backend, while
static files, built frontend assets, and client-side routes remain owned by
Nginx. When `up-prod` or `deploy-release` replaces the backend, Compose restarts
Nginx so it resolves the new container address. Its bare `/admin` redirect
remains relative so the private HTTP origin never downgrades the public HTTPS
scheme.

Existing React/Vite children adopting this behavior should copy the host-ingress
Compose overlay and Nginx template together, plus the proxy's Compose dependency
restart and the admin checks from the root Makefile. Keep the child's hostnames, loopback ports,
Compose identity, release registry, CSP additions, and application-specific
promotion or backup checks in the child. Server-rendered children already use
their profile-owned Nginx release topology and should retain that boundary.

### Optional operational and dead-man monitoring

The scaffold's Django `app.monitoring` architecture provides persisted check
state, failure/recovery transitions, the
`monitor_operational_integrity` management command, backup/restore freshness
checks, and a restartable Compose `monitor` service. Projects add their own
domain checks to `operational_checks()` without replacing that infrastructure.

The optional production profile reports aggregate operational health to an
external monitoring provider with content-free HTTPS POSTs. Create three
Healthchecks-compatible checks at the provider: one each for operational
availability, successful backups, and successful isolated restore
verification. Enable failure and recovery notifications at the provider. The
same transition service also retains a generic email backend for projects that
select `MONITOR_NOTIFICATION_BACKEND=email`; the external production profile
does not use application SMTP.

Store each secret ping URL in its own project-local file; never put a ping URL
in `.env.prod` or a Compose environment value:

```bash
install -d -m 0700 deploy/secrets
printf '%s\n' 'https://provider.example/ping/operational-id' \
  > deploy/secrets/monitor-operational-url
printf '%s\n' 'https://provider.example/ping/backup-id' \
  > deploy/secrets/monitor-backup-url
printf '%s\n' 'https://provider.example/ping/restore-id' \
  > deploy/secrets/monitor-restore-url
chmod 0600 deploy/secrets/monitor-*-url
make monitor-check-external-prod
```

The files are ignored by Git and mounted read-only under `/run/secrets`. With
server-rendered Django, make the files readable by the monitor's `app` user
(UID 10001). For secrets stored elsewhere, set `MONITOR_OPERATIONAL_URL_PATH`,
`MONITOR_BACKUP_URL_PATH`, and `MONITOR_RESTORE_URL_PATH` to host file paths.

Configure the provider schedules to match these bounded defaults:

| Check | Expected period | Grace period |
| --- | ---: | ---: |
| Operational | 5 minutes | 10 minutes |
| Backup | 24 hours | 6 hours |
| Restore verification | 7 days | 24 hours |

Intervals are constrained to 60 seconds through 7 days; grace periods are
constrained to 60 seconds through 24 hours. Override a value in `.env.prod`
with `MONITOR_<CHANNEL>_INTERVAL_SECONDS` or
`MONITOR_<CHANNEL>_GRACE_SECONDS`, update the provider to the same values, then
run `make monitor-check-external-prod` again.

Set `MONITORING=1` in `deploy/.env.prod` to enable the restartable operational watcher:

```bash
make up-prod
make logs-prod-monitor
make down-prod
```

Backup and restore-verification jobs should wrap their real command so the
provider receives `start`, `fail`, and success events while the command's exit
status is preserved:

```bash
python -m app.manage monitor_job backup -- ./backup-command
python -m app.manage monitor_job restore -- ./isolated-restore-verification
```

Those job containers need only their channel's URL file mounted read-only and
the matching `MONITOR_<CHANNEL>_URL_FILE` environment variable pointing to it.
A success after a failure or missed deadline is the provider's recovery
signal. The wrapper preserves the underlying job's exit status even if the
monitoring provider is unavailable.

## Make Targets

```bash
make help
```

## Environment

- **Backend**: Reads environment via `django-environ`. No defaults for secrets in prod.
- **Frontend**: Uses Vite. Environment variables prefixed with `VITE_`.
- **Dev**: SQLite default.
- **Prod**: Postgres required (`deploy/.env.prod`).

## Directory Layout

```
backend/      # Django project
frontend/     # React app (Vite)
deploy/       # nginx configs, docker-compose
.vscode/      # VS Code workspace settings
```

## Contributing / Forking

- Fork this repo for new projects.
- Update `README.md` with project-specific details.
- Adjust Django apps, models, and React components as needed.
- Replace the TLS certs in `deploy/nginx/certs` with your real ones in prod.

---

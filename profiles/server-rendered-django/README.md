# Server-rendered Django profile

This optional profile is for applications whose HTML is rendered by Django.
It is selected through one committed switch; it does not copy, replace, or
delete scaffold files. The inactive React/Vite implementation stays tracked so
future scaffold merges can update both profiles normally.

## What the profile provides

- Full-Docker development with one Django application service and PostgreSQL.
- PostgreSQL for development, tests, and CI; the supported workflow does not
  use the development SQLite fallback.
- Project-scoped Compose resources and a configurable loopback-only port.
- A persistent PostgreSQL volume. `make down-dev` preserves it; `make rm-dev
  CONFIRM="containers volumes"` removes it.
- The same Make interface for developers and CI: `prepare-prod`, `setup`, `up-dev`, `down-dev`,
  `rm-dev`, `deps-lock`, `format`, `lint`, `typecheck`, `test`, `coverage`,
  `migrations`, `migrate-dev`, `superuser-dev`, `shell`, `check`, `verify`, `precommit`,
  `build`, and `smoke`.
- Ruff formatting and linting, strict MyPy, pytest, total and changed-line
  coverage, migration-drift checks, Django deployment checks, a multi-stage
  non-root production image, and routed smoke tests.
- The scaffold's optional monitoring code and loopback host-ingress boundary.

The active profile has no frontend service and invokes no React, Vite, pnpm,
or frontend quality gate. It contains no Wagtail or project-specific domain,
content, credential, hostname, path, or deployment configuration.

## Immutable release topology

The production Compose definition contains a two-image application set:

- `-backend` is the non-root Django/Gunicorn image. Django writes uploaded files
  to the persistent `media` volume, and Gunicorn is never published directly
  to a host port.
- `-web` is a non-root, application-owned Nginx image. It proxies all dynamic
  routes to Gunicorn and mounts `staticfiles` and `media` read-only.

The web origin binds only to loopback. Set its port with `HTTP_PORT`
in `deploy/.env.prod` (default `18080`). A separately
owned host reverse proxy routes the public hostname to that origin and owns
TLS. It does not join the application network, receive application credentials,
mount application volumes, or access the Docker socket.
`HOST_INGRESS=1` is the shared production default; `prepare-prod` uses
the same `HOST_INGRESS`/`LOCAL_TLS` input preparation as the React/Vite profile.

The Compose definition does not hide application initialization in a container
entrypoint. Release automation must explicitly run Django's production checks,
`migrate`, and `collectstatic` with the selected backend image before starting
the full image set. In particular, `collectstatic` must populate the shared
`staticfiles` volume when that volume is new.

The selected profile supplies those explicit operations through the stable
release Make interface. Initialization starts only PostgreSQL, then uses
one-shot containers from the recorded backend image for the production check,
migrations, and static collection. A failed operation therefore leaves the
currently deployed application and web containers in place; only successful
initialization permits `up-prod` or `up-ephemeral` to start the
persistent application and web services. Neither path builds an image during
deployment.

Selecting an older manifest is an application-image rollback only when the
current database schema remains compatible with that application version.
Running `migrate` from the older image does not automatically reverse migrations
introduced by a newer release. When the schema or uploaded media is incompatible,
database and media restoration is a separate, explicitly authorized recovery
operation using the project's backup/restore procedure.

The downstream application adds Wagtail, models, upload forms, storage policy,
and backup/restore integration without changing this proxy boundary. A project
that replaces the local media volume with object storage owns that explicit
adaptation and its credentials; no object-storage or host-proxy credentials
belong in the generic scaffold web image.

### Exercise the production topology in ephemeral

In the multi-profile scaffold repository, use the profile-local wrapper so the
React/Vite default selection remains unchanged:

```sh
make build SCAFFOLD_PROFILE=server-rendered-django
profiles/server-rendered-django/ephemeral up
profiles/server-rendered-django/ephemeral smoke
profiles/server-rendered-django/ephemeral down
```

`up` uses the recorded image manifest and the same initialization/deployment
recipes as production, with test inputs and an isolated `<project>-ephemeral`
database and volumes. A local-only TLS ingress replaces shared host ingress.
The application origin remains loopback-only. HTTP at
`http://127.0.0.1:18082` redirects to HTTPS at `https://127.0.0.1:18445`; the
locally generated certificate causes the expected browser warning. `smoke`
accepts that test certificate and verifies the redirect, customer page, admin
redirect, and secure CSRF cookie. `down` stops the stack while preserving its
database, static, and media volumes. Set `HTTP_PORT` and `HTTPS_PORT` in the selected ephemeral example when those loopback ports are occupied.

In a downstream repository that selects this profile, the equivalent commands
are `make prepare-ephemeral EXTRA_ARGS='--host-ingress 0'` followed by
`make up-ephemeral`, `make verify-ephemeral`, and `make down-ephemeral`.
These use standalone ingress with disposable certificates and separate ports.
`make rm-ephemeral CONFIRM="containers volumes deployment-state"` removes disposable test volumes and deployment state.
`make up-prod` uses the same recorded deployment with production configuration.

## Select the profile

Edit `deploy/.env.common`:

```make
SCAFFOLD_PROFILE=server-rendered-django
CI_PROFILES=server-rendered-django
```

The first setting selects the behavior used by developers. The second lists
the profiles CI should verify. The scaffold repository lists both profiles so
it tests its full catalog; a derived project should list only its active
profile.

Do not copy or remove files. Leave the inactive `frontend/`, pnpm, and
React/Vite profile files tracked. They are dormant under this selector, and
retaining them prevents modify/delete conflicts when merging later scaffold
improvements.

As with React/Vite, `make up-dev` starts development services without applying
migrations. Run `make migrate-dev` explicitly when initializing a database or
applying committed schema changes; restarting services does not change schema.

Then exercise the profile through its stable contract:

```bash
make ci-ephemeral
make precommit
make deps-lock
```

`make deps-lock` refreshes the selected profile's package lockfile and image
digest pins using Docker. It does not require uv on the host.

Set a unique project name and unused port when the directory defaults are not
suitable:

```bash
make up-dev PROJECT_NAME=example-site HTTP_PORT=18123
make migrate-dev PROJECT_NAME=example-site HTTP_PORT=18123
make verify-dev PROJECT_NAME=example-site HTTP_PORT=18123
make down-dev PROJECT_NAME=example-site HTTP_PORT=18123
```

## Downstream boundary

Downstream projects change the selector and add only application concerns.
For Crane's Castle, Wagtail, website settings, content models, logging,
middleware, and deployment values remain in its own PR. They do not belong in
this generic profile.

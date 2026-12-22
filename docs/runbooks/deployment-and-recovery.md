# Deployment and recovery

This runbook covers the production AIST Docker Compose deployment on Ubuntu
amd64. Use the repository quick start for local development.

## Provision the host

Use the [Ansible deployment guide](../../infra/ansible/README.md) to select the
host and checkout, supply a private env file, and prepare persistent storage and
TLS. The default `prepare` phase starts no application containers. Restore state
before using the `start` phase on a relocation target.

Routine application releases use `./scripts/deploy-prod.sh` from that checkout.
The wrapper validates a single HTTPS origin, builds images, stops application
writers, applies migrations, starts services and checks runtime readiness and
TLS. It reads deployment values from the selected env file through Compose;
application values exported in the invoking shell cannot override that file.

The Compose files carry no default for `DD_SECRET_KEY`, `DD_CREDENTIAL_AES_256_KEY`,
`DD_DATABASE_PASSWORD` and `FIELD_ENCRYPTION_KEY`: Compose refuses to start until the
env file sets them. `AIST_SERVICE_TOKEN` defaults to empty. Set unique values for:

```dotenv
DD_SECRET_KEY=<long-random-django-secret>
DD_CREDENTIAL_AES_256_KEY=<32-byte-random-key>
DD_DATABASE_PASSWORD=<random-database-password>
FIELD_ENCRYPTION_KEY=<deployment-specific-field-encryption-key>
AIST_SERVICE_TOKEN=<random-internal-service-token>
```

`scripts/deploy-prod.sh` also runs the `aist_deployment` deployment check, which
fails while any of the first four is empty or a value once published with AIST or
the embedded platform, and while the GitHub App is configured without
`WEBHOOK_SECRET`. Keep these values in the deployment secret store, not in the repository. Rotating
an encryption key requires a data migration or restore plan; replacing it without
that plan can make stored credentials unreadable.

### Rotate a published database password before the first deployment with the check

The Postgres image applies `POSTGRES_PASSWORD` only when it initializes an empty data
volume. A deployment whose volume was initialized with the published password keeps
that role password after the env file changes, so set the new password in the
database first, then in the env file:

1. `docker compose --env-file <env-file> exec postgres psql -U defectdojo -d defectdojo -c "ALTER ROLE defectdojo PASSWORD '<new-password>'"`
2. Set `DD_DATABASE_PASSWORD=<new-password>` in the env file.
3. Run `./scripts/deploy-prod.sh`.

## Keep the embedded platform defaults

Two settings of the embedded DefectDojo foundation are set deliberately by the
AIST Compose files, against the foundation's own defaults. A deployment that
overrides them loses platform behavior AIST depends on:

```dotenv
DD_V3_FEATURE_LOCATIONS=False
DD_DJANGO_ADMIN_ENABLED=True
```

`DD_V3_FEATURE_LOCATIONS` switches report import to the foundation's newer
representation of a web location. AIST's DAST deduplication correlates findings
through the endpoint records an import writes today, so enabling it leaves DAST
findings uncorrelated. Moving deduplication onto the newer representation is an
open design decision, not a configuration change an operator can make.

Enabling it also turns on per-save validation across the foundation's core
records — findings, products, engagements and product types are validated in
full on every write. Imports that the platform accepts today can start failing
on records whose stored values predate that validation, so the flag is not a
setting to flip on a running deployment to try it out.

`DD_DJANGO_ADMIN_ENABLED` keeps the Django administration site mounted under
`/aist-admin/`. Superusers use it as the fallback surface for organization
integrations, stored VPN credential indicators, and the membership audit log
when the REST API or the client UI cannot be reached. That area stays
superuser-only. The foundation ships this setting off, so an environment that
drops the variable silently loses the fallback.

Apply both to every service that runs application code — the web service, Celery
Beat, the Celery workers, and the startup initializer — so a worker never
imports under different rules than the request that queued it.

## Password lockout and client addresses

Ten failed passwords for one account, whichever username or email spelling was
typed, lock its password sign-in for `DD_AIST_LOGIN_LOCKOUT_MINUTES` (default 30).
Failures are counted under the account's username, so to unlock it sooner run
`python manage.py axes_reset_username <account username>` in the web service
container. The administrator sign-in page also has the embedded platform's own
per-process rate limit, which does not block requests by default.

Request throttles key anonymous callers by the address in `REMOTE_ADDR`, which
nginx sets from the connection. Set `DD_AIST_NUM_PROXIES` to the number of
trusted proxies in front of nginx (default 0) so the right `X-Forwarded-For`
entry is used; a value larger than the real number of proxies lets a client
choose its own throttle key.

## Execution task limits

`AIST_PIPELINE_TASK_TIME_LIMIT` controls the hard time limit of one SAST or DAST
execution task, in seconds. Set it in the deployment environment consumed by the
Celery workers. Its default is `0`, meaning unlimited: a large project's build
and analysis can run longer than 12 hours. Other Celery tasks retain their existing
limits, including the global 12-hour default.

A positive value caps the whole execution attempt, including SAST build and
analysis together. It does not add resumable SAST builds: a lost SAST task finishes
with warnings. DAST can resume a saved provider run; see
[DAST recovery](dast-operations.md#cancel-and-recover).

The task uses an infinite hard timeout for the unlimited setting because both
`None` and `0` inherit pool defaults in the installed Celery/Billiard path.
This setting introduces no soft timeout. Keep the global Celery soft timeout
disabled on execution workers: an explicitly configured global soft timeout is
still inherited and can interrupt a build or provider observer.

Apply the same setting to all execution workers and restart them after changing
it. The change applies to new deliveries, not attempts already executing in a
worker pool. Removing the duration limit does not protect an execution from
worker failure or a deployment restart; drain active work before restarting.

## Preserve database state

Set an explicit host path for PostgreSQL data in the deployment environment:

```dotenv
COMPOSE_PROJECT_NAME=aist
AIST_POSTGRES_DATA_DIR=/absolute/path/to/postgres-data
```

`docker compose down` keeps this data. Do not use `docker compose down -v`
during a routine update because it removes named volumes.

The PostgreSQL 18 image stores its cluster at `/var/lib/postgresql/18/docker`.
Compose mounts the configured host directory at `/var/lib/postgresql`, so the
cluster lives under `18/docker` inside `AIST_POSTGRES_DATA_DIR`. The test
overlays replace that same mount with their own named volumes.

### Recover a deployment using the previous mount

An existing deployment may still mount its configured directory at
`/var/lib/postgresql/data`, with an additional anonymous volume declared at
`/var/lib/postgresql`. Inspect the effective filesystem before deciding where
the cluster lives: a `data -> .` symlink can make both mounts resolve to the
parent directory, with the configured host directory holding the active
cluster. `docker inspect` mount destinations and `SHOW data_directory` alone
do not establish which backing directory supplies the files.

1. Inspect the running database before stopping or recreating it:

   ```bash
   docker compose --env-file .env exec -T postgres \
     sh -c 'psql -X -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Atc "SHOW data_directory"'
   docker inspect "$(docker compose --env-file .env ps -q postgres)" \
     --format '{{json .Mounts}}'
   docker compose --env-file .env exec -T postgres \
     sh -c 'ls -ld /var/lib/postgresql/data; readlink -f "$PGDATA"; awk '\''/\/var\/lib\/postgresql/ {print}'\'' /proc/self/mountinfo'
   ```

   Resolve named-volume driver options with `docker volume inspect`. Confirm
   the backing directory using the effective mount entries and matching file
   inodes, for example the cluster's `PG_VERSION`, on the host and in the
   container. Do not move or overwrite data based only on a textual path match.

2. Take a logical backup from the running database and verify restoration into
   an isolated PostgreSQL 18 instance. Preserve database roles, extensions, the
   application image, configuration, encryption keys, and media alongside it.
3. Schedule a write freeze: stop new requests and launches, drain active and
   reserved tasks, then stop Beat, workers, and other database writers. Take a
   final logical backup and stop PostgreSQL cleanly.
4. Preserve the host directory and anonymous volume. If the active cluster is
   already under `18/docker` in the configured host directory, no data transfer
   is needed: change only the mount destination. Otherwise, for a same-version
   repair, copy the complete stopped cluster volume to an empty staging
   directory, preserving ownership and permissions. Check the copy before
   moving it into the configured host directory, retaining its previous
   contents separately. Alternatively, restore the final logical backup into
   a fresh PostgreSQL 18 cluster there.
5. Recreate only PostgreSQL with the corrected Compose mount. Confirm
   `SHOW data_directory`, the effective mount source, cluster system identifier,
   database counts, and migration
   history before starting application writers. Recreate once more while
   writers are stopped and confirm that the data persists.
6. Resume the application using its recorded image revision. Verify login,
   finding access, source files, and background work. Retain the previous
   volume and backups until recovery has been accepted.

Changing a named volume's bind source in `.env` does not update an already
created volume's driver options. Inspect the actual source before restarting;
use an explicitly prepared new volume if the host path changes.

Backups must read the running database through `pg_dump`, or use a supported
physical backup procedure. An ordinary archive of a running PostgreSQL data
directory is not a consistent physical backup. A successful archive upload does
not establish recoverability; test restoration and monitor backup freshness.

## Configure TLS

Production commonly uses a host-managed certificate mounted into Nginx:

```dotenv
USE_TLS=true
GENERATE_TLS_CERTIFICATE=false
DD_HTTP_PORT=80
DD_TLS_PORT=443
ACME_WEBROOT_HOST=/absolute/path/to/acme-webroot
NGINX_SSL_HOST_DIR=/absolute/path/to/nginx-ssl
```

After issuing or renewing the certificate, place `fullchain.pem` at
`nginx.crt`, place `privkey.pem` at `nginx.key`, restrict the key permissions,
validate the Nginx configuration, and reload Nginx.

```bash
docker compose --env-file .env exec -T nginx nginx -t
docker compose --env-file .env exec -T nginx nginx -s reload
```

For an internal hostname without certificate issuance, use the playbook's
persistent self-signed mode. It generates a hostname SAN and preserves the key
and certificate on repeated runs. Distribute the public certificate to clients
and runtime trust stores that call AIST, and arrange replacement before expiry.
Do not disable TLS verification. See the Ansible guide for renewal and validation.

## Relocate a stopped installation

The [Ansible relocation command](../../infra/ansible/README.md#relocate-an-existing-installation-with-one-command)
automates preparation, freeze, snapshot transfer, restoration and deployment.
The following sequence describes its data boundaries and the acceptance checks
that follow it.

1. Stop user writes, Beat and other launch producers; finish or cancel all
   pipelines through supported lifecycle operations, and wait until no local
   triage batch is open: pending, running or cancelling (see
   [Retriage a finished pipeline](#retriage-a-finished-pipeline)), since a
   finished pipeline being retriaged still reads its checkout. Check active execution
   leases, active/reserved/scheduled Celery tasks and broker queues. Keep a
   record of counts and the exact application, submodule and image revisions.
2. Stop workers, the AI bridge and web ingress. Preserve the existing `.env`,
   encryption keys and service tokens in restricted backup storage. Copying an
   installation must not generate replacement encryption keys.
3. Take a final consistent `pg_dump -Fc`, verify its checksum and restore it to
   an isolated PostgreSQL instance before relying on it. Archive media and
   retained analyzer output after writers have stopped. Keep these archives and
   the database snapshot together, with a manifest and an off-host copy.
4. Prepare the target host. Restore into an empty database using the same
   PostgreSQL major version. For a custom-format dump, run `pg_restore
   --exit-on-error --no-owner` with the target database's configured user. Start
   only PostgreSQL for restoration; keep application initialization, workers
   and Beat stopped until data and media are ready.
5. Restore the media volume and `/tmp/aist/output` at their existing container
   paths. Keep the `/tmp/aist` mount: its `projects` child contains disposable
   per-run checkouts and can start empty once every pipeline is terminal and
   no local triage batch is open.
   New Git runs clone their sources; uploaded archives remain in media. Preserve
   any triage output needed for audit. Do not remove the whole workspace root
   or assume all children are rebuildable.
6. Set the target origin consistently in `DD_SITE_URL`, `PUBLIC_BASE_URL` and
   `AIST_DOMAIN`, including host/CSRF allowlists and persistent TLS paths. Leave
   SMTP identity and credentials unchanged. Keep the DAST gateway on its
   existing host, with its token and CA. Remove an obsolete DAST VPN selection
   through integration configuration, then revalidate and synchronize targets.
7. Start the prepared release. Migration `0061` converts stored source links to
   root-relative paths without changing finding hashes or source versions.
   Unrecognized source-link metadata stops the migration with its record ID;
   investigate it before retrying, rather than leaving mixed link formats.
8. Compare database counts and check login, organization isolation, project and
   finding pages, source snippets, media downloads, SCM access, SMTP and AI
   configuration. Run one controlled SAST pipeline and one DAST pipeline,
   then verify result import, source access and terminal status.
9. Run the new backup job and test restoration. Keep the old host stopped and
   retain its verified pre-migration snapshot until acceptance. Never allow
   both hosts' schedulers or workers to operate on divergent copies of the data.

The daily database timer creates custom-format dumps, validates their table of
contents and records checksums. An optional configured rclone destination gets
the completed dump and checksum before local retention runs. Media, retained
output, deployment secrets and TLS keys need their own protected backups. A dump
listing alone does not demonstrate recoverability; repeat isolated restore tests.

## Restore a PostgreSQL backup

Stop application writes and select the intended snapshot explicitly. Verify its
checksum, create an empty target database, then stream the custom-format dump
into PostgreSQL:

```bash
docker compose --env-file .env exec -T postgres \
  sh -c 'pg_restore --exit-on-error --no-owner -U "$POSTGRES_USER" -d "$POSTGRES_DB"' \
  < /path/to/verified-backup.dump
```

This command expects an empty database; it deliberately does not erase existing
data. Older gzip SQL backups require `gzip -dc` piped to `psql -v ON_ERROR_STOP=1`.
Restore media and retained output before starting the application, then verify
counts, migrations, login, project listing and representative source files.

## Release a change to queued task arguments

Celery tasks already queued when the workers restart run with the arguments the
previous release published. When a release changes what a task takes, its
release notes name the task. Before deploying such a release, stop new launches
and wait until the broker queue is empty and no worker holds a reserved message
of a named task:

```bash
docker compose --env-file .env exec -T valkey valkey-cli llen celery
docker compose --env-file .env exec -T celeryworker \
  celery --app=dojo inspect reserved
```

When the release notes say that a release changes how a local triage session
reports its end, a session started by the previous release cannot finish its
pipeline afterwards. Before deploying, stop every pipeline in
`WAITING_RESULT_FROM_AI` that is triaged locally, and after deploying run
`retriage_pipeline` for each of them.

## Retriage a finished pipeline

A finished pipeline whose local triage left findings without an AI response can
be triaged again in the worker container, which holds the pipeline sources:

```bash
docker compose --env-file .env exec -T celeryworker \
  python3 manage.py retriage_pipeline <pipeline-id>
```

The command refuses a pipeline that is not finished, is not triaged locally, has
batches still open, or whose sources are gone. A finished pipeline's sources are
removed when its project's next run starts, so a retriage is possible only until
then. It takes every active finding of the pipeline without an AI response and
without an analyzer verdict, regardless of the launch's AI filter, so it can
send more findings than the run left unanswered; each batch holds one worker
for its session. It does not change the pipeline's status; the pipeline log
reports each batch and the findings still without a response. The pipeline
keeps its sources, and cannot be deleted, until its batches end. A pipeline
stopped during its triage is recovered the same way once its running session
has ended. To list pipelines with open batches, for example before a
relocation:

```bash
docker compose --env-file .env exec -T postgres \
  sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB"' <<'SQL'
SELECT pipeline_id, state, count(*) FROM aist_localtriagebatch
WHERE state IN ('PENDING', 'RUNNING', 'CANCELLING') GROUP BY 1, 2;
SQL
```

## Validate the deployment

```bash
docker compose --env-file .env ps
docker compose --env-file .env logs --tail=200
docker compose --env-file .env exec -T nginx nginx -t
```

The required long-lived services are Nginx, Django, PostgreSQL, Valkey, Celery
Beat, Celery workers, and the local AI bridge. The deployment wrapper fails if
any of them is absent after startup.

For certificate validation:

```bash
docker compose --env-file .env exec -T nginx \
  openssl x509 -in /etc/nginx/ssl/nginx.crt \
  -noout -issuer -subject -dates -ext subjectAltName
```

## Roll back an application release

1. Record the failing application and database revisions.
2. Restore the previous known-good application revision and its pinned submodules.
   For a data migration, restore the matching pre-upgrade database snapshot too;
   reversing a migration marker does not reconstruct the old source-link origins.
3. Restore the previous certificate pair if TLS changed.
4. Re-run the supported deployment wrapper.
5. Validate Nginx, migrations, service health, login, and project access.

Do not manually delete launch requests, execution leases, or pipeline rows as a
recovery shortcut. Use the application reconciliation and supported database
restore procedures so durable execution history remains consistent.

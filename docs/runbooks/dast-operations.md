# DAST operations

This runbook covers the AIST side of DAST onboarding, launch, cancellation,
manual import, and provider contract promotion. Every operation here except
manual import is a
[platform-administrator operation](../security/access-control-and-roles.md#platform-administrator-operations);
manual import requires project-operate permission (Maintainer or Owner).

API examples below are relative to the platform-administrator API,
`/aist-admin/api/v2/aist/`, unless a path says otherwise. It accepts a
platform administrator's session or stock DRF token
(`Authorization: Token <key>`) and refuses every personal access token.

## Prerequisites

Obtain a provider-generated v2 onboarding bundle. For a private gateway, also
prepare an active VPN integration owned by the same organization. Do not copy
the service token or custom CA into launch parameters, environment files, or
logs.

## Onboard and synchronize

1. In **Organization → Integrations**, import the onboarding bundle.
2. Select the DAST VPN when the gateway is private.
3. Run integration validation.
4. Wait for target and capability synchronization. A validation that reaches
   **Ready** starts it automatically. While it is pending or running, the
   integration's **Synchronize** button shows **Synchronizing…**; when it
   settles, a notification reports the result and the page reloads targets,
   bindings, readiness, and launch configurations. Use **Synchronize** later to
   refresh the catalog on demand.

Continue only when validation is **Ready**, synchronization succeeded, and at
least one target is available. A private gateway without an active credentialed
DAST VPN should remain not ready.

To edit an integration later, leave the bundle field empty when only the name or
the DAST VPN changes; the stored connection and token are kept. Changing the
gateway URL, CA, integrator identity, or fingerprint needs a bundle carrying the
matching token. A replaced connection or a changed route re-runs validation, so
wait for **Ready** again before relying on the integration.

API clients use the organization DAST import, onboarding, disable, capability
synchronization, and target-list endpoints of the platform-administrator API.
Integration validation is the ordinary integration action under
`/api/v2/aist/integrations/<integration_id>/validate/`, which only a platform
administrator can run on a DAST integration.
Starting a synchronization only reserves it; poll
`dast-integrations/<integration_id>/onboarding/` and read
`dast_state.sync_status` until it leaves `PENDING` or `RUNNING`. The
states are described in
[catalog synchronization](../integrations/dast.md#catalog-synchronization).

## Bind a target to a project

From the organization integration, select an available target and create a
binding for the AIST project. Review:

- the source-repository identity expected by the target, when it declares a
  repository-trigger requirement; a target with no such requirement (a
  fixed-surface or declared-stand scenario) is bound without one, and the
  binding rejects a source identity if one is supplied;
- the current capability revision and schema;
- every required target parameter;
- whether the binding is enabled — a disabled binding neither launches nor
  accepts an imported result.

The ready state should show no unresolved integration, capability, parameter,
source, or VPN issue. If the provider revision or schema changed, reload the
catalog and review the new snapshot instead of reusing stale defaults.

## Start once or create a launch configuration

For a single run, open **Start pipeline** in the administration area, select
**DAST**, then choose the
project, enabled binding, and target parameters, plus an explicit Git source
version when the binding's target requires a repository trigger. This path
creates a durable request but does not save a preset.

For reuse or scheduling, create a DAST launch configuration in the launch
dashboard. The preset stores its binding and schema-validated parameters, and
a Git trigger only when the binding's target requires one. Start it from the
dashboard or enqueue it through the API:

```text
POST projects/<project_id>/launch-configs/<config_id>/start/
```

A successful enqueue returns a launch-request identity. It does not guarantee
that a pipeline already exists. Observe the launch request until it contains a
pipeline identity, then follow that pipeline for execution progress and logs.

A readiness conflict is authoritative. Correct the integration, binding,
capability, source, parameter, or VPN condition rather than attempting to bypass
admission.

## Schedule or run once

Configure the schedule on the launch configuration with a five-field cron and
enabled state. DAST capacity is one integration slot and is not operator
configurable. **Run once** queues an immediate request without changing the cron
or recorded last tick.

Scheduled and immediate requests use the same authorization, readiness,
capacity, connector, and result path. See
[scheduled pipeline launches](../product/scheduled-pipeline-launches.md).

## Cancel and recover

Use the pipeline **Stop** action or:

```text
POST pipelines/<pipeline_id>/stop/
```

AIST persists cancellation intent before contacting DAST. The signal that stops
the run's own containers is dispatched to a worker, the only process that can
reach them, so a stop needs a healthy worker as much as it needs a reachable
provider. Temporary provider unreachability can leave the pipeline waiting for
reconciliation. The stop worker repeats delivery every 15 seconds until the DAST
pipeline is terminal, so a stop requested while a replacement connector is being
started is delivered once that connector exists. Do not delete launch requests,
leases, or pipeline rows to force completion; that removes the durable state
needed for safe retry and recovery.

Cancelling the launch request from the queue also requests a provider stop when
its pipeline has started, including while recovery has republished the request.
The request remains available for resume and keeps its lease until completion.

When a run appears stuck, check in order:

1. the AIST pipeline and connector logs;
2. whether background workers are running and consuming tasks;
3. DAST integration readiness and VPN health;
4. the provider run identified by the AIST correlation value;
5. whether reconciliation later records a terminal provider outcome.

### What ends a run

A long scan is not a stuck one. AIST waits for a terminal provider outcome or an
explicit cancellation. Provider silence does not end a run; unreachable and
stop-pending attempts retry with backoff from 15 seconds up to five minutes. A
launch DAST refuses ends as **DAST refused the launch**; correct what the pipeline log
names and launch again.
The former execution, provider-stall and unreachable-grace timeout settings are
no longer used.

SAST and DAST use the shared `AIST_PIPELINE_TASK_TIME_LIMIT`, defaulting to `0`
(unlimited). See [execution task limits](deployment-and-recovery.md#execution-task-limits)
for configuration and restart requirements. A dead attempt with a saved running
provider identity and an unreleased lease is resumed by reconciliation.

Deploy the updated application and its `sast-pipeline` submodule together before
allowing recovery. The connector image is checked against its source digest and
rebuilt when needed.

### Reconnect to a live provider run

Automatic reconciliation normally handles a dead task whose provider run is still
`RUNNING`. To remove a confirmed orphan manually:

1. Check the provider run is alive. Record the pipeline's `run_id`, `log_cursor`,
   launch-request task ID and lease. Confirm the Celery task is in a terminal
   result state (`FAILURE`, `REVOKED` or `SUCCESS`) and no worker is still executing
   it. Do not use this procedure to replace a healthy observer.
2. Pause automatic reconciliation/dispatch on the worker host while inspecting and
   removing the orphan, so recovery cannot replace it between these steps. Confirm
   no reconciliation or dispatch task is already in flight. The pipeline must still
   be nonterminal, its launch request dispatched, and its lease unreleased.
3. On the Docker host that owns the connector, substitute the pipeline ID below.
   Kill only the connector with **SIGKILL**, then wait until its `--rm` container
   disappears. Never use `docker stop` for reattachment: SIGTERM asks the connector
   to stop the provider run. Keep the VPN sidecar alive.

   ```bash
   pipeline_id=5444ec565ecd487fbdaeb4bccc75e3b9
   connector="sast_aist-dast-connector_v2_${pipeline_id}"
   docker inspect --format '{{.Id}} {{.State.Status}}' "$connector"
   docker kill --signal=KILL "$connector"
   docker ps -a --filter "name=^/${connector}$" --format '{{.ID}} {{.Status}}'
   ```

4. Once the last command shows no container, re-enable dispatch/reconciliation and
   let the normal reconciliation pass run. It records
   `EXECUTION_RECOVERY_REPUBLISHED`, replaces the task ID and renews the same lease.
   Verify the pipeline remains executing, the connector observes the original
   `run_id`, and logs advance from the saved cursor. Cancellation intent, if present,
   is preserved and delivered as a stop request.

A pipeline already marked `FINISHED_WITH_WARNINGS` with a released lease is not
automatically reopened. Do not simply publish another task or clear its status:
the integration slot may already belong to another launch. Such an incident needs
an operator-reviewed repair of the request, pipeline and capacity ownership before
reattachment. Alternatively, leave the provider running and import its completed
report through [manual import](#import-an-external-result).

### VPN sidecars during a long run

An execution keeps its VPN sidecar for as long as it runs. The periodic sweep that
reclaims leaked sidecars (`AIST_VPN_ORPHAN_MAX_AGE_MINUTES`, default 240) never
removes one that a live pipeline still owns, and never touches a warm-egress
sidecar, which its own idle reaper retires. Do not treat that age as a run limit:
lowering it does not shorten scans, and it is not the setting to change if a run is
taking too long.

For a schedule that does not launch, inspect its persisted last-attempt time,
error code, and safe error explanation before changing cron or readiness state.
Do not repeatedly recreate the schedule: the stored due tick is the recovery
anchor after an admission failure.

## Watch and steer a run's work queue

On the administrative pipeline page of a DAST run (superusers only), use the
**DAST queue** block. It lists the job holding a claim, the work waiting behind
it, any operator hold, and the leads the run declined; filter by status or
phase, search, sort by a column, and open a row for its full detail. The block is present for a
DAST run from the start; the queue becomes addressable once the provider accepts
the run, so a scan can be watched while it is still going. A finished run is
read once and not polled again, so its block is a record of what the run did,
unless an operator commands it: its queue is then read until the change shows.

Nothing in the web process reaches the gateway: a background worker sends every
command and, while a page is open, reads the queue on the interval the gateway
asks for. With no page open nothing reads it, so an old queue on first opening
is not a fault. The block
re-reads what that worker stored every few seconds, and **Refresh** asks for a
gateway read at once, but either way it keeps showing the queue it has until a
worker stores a newer one, and a command's receipt arrives shortly after the
click rather than with it.

Everything the block offers comes from the gateway, so check the DAST side
first when a control is missing:

| What you see | What to check |
|---|---|
| "This run's queue is not available" | Whether this integrator still holds `queue:read` for this run on the gateway, and whether the run still exists there. An old run whose target left the token's allowlist answers this way and is not an AIST fault. When the reason shown is that the gateway sent a queue this build will not render, see [Promote a provider contract change](#promote-a-provider-contract-change) |
| Read-only, with the capabilities it holds named | Whether `queue:control` (and `run:annotate` for notes) is granted to this integrator on the DAST side. These are granted per integrator and none is granted by default |
| A warning that rows could not be read, naming them | Whether the DAST side now publishes a queue shape this AIST version predates. Take the named rows to the DAST side: the worker log records the same identity with the reason that row was unreadable, and a row whose own identity could not be read is counted but cannot be named. The totals stay correct, and the rows return once a build that knows the new shape is deployed; see [Promote a provider contract change](#promote-a-provider-contract-change) |
| A refused command naming a field and its allowed values | The gateway's own refusal. Correct the field and send it again. A refusal on the queue revision means the run moved on — re-read and decide against the current queue |
| A command that cannot be sent at all | Whether the row still advertises that action. An action the gateway no longer offers, or never granted, has no address and is not sent |
| The block says the provider has not reported a run yet | Nothing yet. A queue is addressed by the provider's run identity, which reaches AIST once the provider accepts the run |
| The block says the gateway has not been read yet, and shows no queue | Whether a background worker is running and consuming tasks, and whether Valkey is reachable. Without either nothing reads the gateway. With a healthy worker, its log says why each read failed ("DAST queue snapshot not refreshed"); check the route to the gateway |
| A command is accepted but no receipt appears | Worker health first, then Valkey, then the gateway. A command is sent by a worker, so a receipt that never arrives is a delivery problem rather than a rejected command. A worker that answered but could not leave the answer where the page collects it logs the receipt or refusal at error level, and the queue itself shows what was applied |
| "Refresh was not accepted", with a server error | Whether the Celery broker is reachable from the web service: no worker could be asked for the read |
| "Refresh was not accepted", naming when it is available again | The per-user rate limit described below, reached by repeated **Refresh** clicks and commands. Nothing is wrong with the run or the integration, and the queue keeps updating by itself. A command sent while the limit holds is reported as not sent |
| "AIST could not read the queue" | Whether the web service is reachable from the browser and the session is still signed in. The block keeps the queue it shows and tries again by itself |
| The block says the gateway has not been re-read, or **Refresh** leaves the queue's age unchanged | Worker health first, then Valkey, then the route to the gateway. The stored queue lives in the database and keeps rendering, but the read travels through the broker to a worker, so freshness stops while either is down and resumes with it |
| "There is nothing newer to read for this run" | Nothing. The run has finished, or the provider has not reported it yet |

Steering, like stopping, is a platform-administrator operation. Do not treat the block as a
substitute for **Stop**: cancelling the pipeline is still the AIST-side action
that records cancellation intent and drives recovery.

An open pipeline page keeps its queue current by itself while its tab is
visible, and that reading is not rate limited. What reaches the gateway on
demand — **Refresh** and commands — is bounded per user by
`DD_AIST_DAST_QUEUE_THROTTLE_RATE` (default `240/hour`), set on the Django
service. Collecting a command's answer reads what the worker stored and is not
rate limited.

## Import an external result

In **Pipelines → Import**, select **DAST Autonomous Scan**, choose the enabled
binding, upload the provider report, and review the validation preview before
confirming. Upload the report envelope itself, not the gateway's terminal
transport response.

For a binding whose target requires a repository trigger, AIST resolves the
effective Git hash from the validated report entry matching the binding's
repository identity; there is no separate revision field to override, and a
report with no matching entry is rejected. For a binding whose target has no
repository requirement, the report must carry no repository identity and the
import resolves to the durable project version representing that DAST target.
Confirmation creates an import pipeline and repeats validation before findings
are persisted.

An autonomous execution retains the same importable artifact at:

```text
<AIST output root>/<product>/<version>/<pipeline_id>/<timestamp>/dast_result.json
```

This is the same product/version/pipeline/timestamp layout used by SAST analyzer
results; a sourceless DAST binding uses `default` as its version. The file is
written atomically and remains after the connector's credential and recovery
workspace is removed. It can therefore be imported again through
**Pipelines → Import** with the original binding without contacting the gateway.

When the report describes its run, the preview also shows the coverage and agent
token spend it reported, so an import whose run examined the wrong surface can be
abandoned instead of confirmed. The same figures appear on the pipeline
afterwards.

## Rotate or disable access

Generate a replacement onboarding bundle through the provider's rotation
operation, then submit it as the integration's new bundle: **Edit** on the
integration, or

```text
PATCH dast-integrations/<integration_id>/onboarding/
{"bundle": { ...replacement bundle... }}
```

The replacement stores the new token and connection together and re-runs
validation. Wait for the new validation generation and capability
synchronization before re-enabling autonomous bindings.

Disable the integration when access must stop. Disable is idempotent: it blocks
new admission, supersedes pending validation and catalog synchronization work,
and disables schedules while preserving configuration and history.

Use **Delete** only for an already disabled, quiescent integration. Deletion is
blocked while a request, pipeline, or execution lease is active. A successful
teardown removes targets, bindings, presets, schedules, and DAST queue-control
records, while pipelines and findings remain available.

## Promote a provider contract change

Refresh the reviewed provider contract snapshot from the AIST repository root:

```bash
./scripts/update-dast-contract.sh /path/to/reviewed/dast/source
```

Review the snapshot and provenance diff, run the compatibility checks, deploy
both reviewed sides to staging, and complete the
[DAST staging compatibility canary](dast-staging-canary.md) before production
promotion.

## Check the target onboarding dialog locally

Use a disposable AIST project whose DAST integration is validated and grants
`targets:onboard`. Run AIST's Celery worker and beat alongside its web application
and the real DAST gateway. Use an operator account with both project-operation
authority and organization-management authority for the integration;
the check creates and cancels a conversation and uploads a test document.

The existing UI runner accepts a connected local stack and a Playwright spec:

```sh
export PLAYWRIGHT_DAST_PROJECT='Your isolated project'
export PLAYWRIGHT_DOCKER_NETWORK='your-test-compose_default'
export DD_ADMIN_USER='your-test-operator'
# Set DD_ADMIN_PASSWORD to that disposable account's password in the environment.
./run-client-ui-tests.zsh --e2e --base-url https://your-test-web-service \
  -- e2e/dast-onboarding.spec.ts --workers=1
```

Omit `PLAYWRIGHT_DOCKER_NETWORK` when the supplied URL is reachable without joining
the test stack's Docker network. This mode leaves the supplied stack running.
The spec exercises create, reply, provider-defined settings, upload, refresh and
cancellation over the actual delivery path. It saves a dialog screenshot under
`client-ui/test-results/`. Without `PLAYWRIGHT_DAST_PROJECT` it reports a skip.
This dialog check does not qualify model research, approval or target execution;
those require the DAST worker and the separate full onboarding acceptance.

With the real DAST onboarding worker and its configured model running, enable the
publication case using `PLAYWRIGHT_DAST_LIVE_MODEL=1` and pass
`--grep 'reviews a real model'` after the runner's `--`. It asks for a missing
address, replies in the same conversation, reviews descriptions and checks,
approves the exact proposal and waits for the ordinary project binding to appear.
The integration must have passed its normal validation; creating its database row
alone does not make it ready for catalog synchronization. The case keeps runtime
verification pending and execution disabled, so it does not qualify an actual scan.

## Common failure conditions

| Symptom | Check |
|---|---|
| Integration not ready | Gateway URL policy, token, CA, explicit DAST VPN, and validation result |
| Validation reports a rejected endpoint | Absolute HTTPS URL with no credentials, query, or fragment, on port 443 or 8443 |
| Validation reports a TLS handshake failure | Gateway certificate chain, the CA carried in the bundle, and whether the gateway serves the hostname in the gateway URL. This is a certificate or naming fault, not a network one |
| Validation reports an unreachable gateway | DAST VPN health, gateway availability, and the listening port |
| Ready, but no targets to bind | Whether the gateway accepts a target-catalog request from this integrator identity. Reaching the gateway and being allowed to list its targets are separate permissions on the DAST side, so validation can succeed while the catalog is refused |
| Synchronization failed | The error code shown with the result, then the same gateway, token, and VPN checks as for validation |
| Synchronization stalled | Whether a background worker is running and consuming tasks. A stalled attempt is presumed lost after 30 minutes; start **Synchronize** again once workers are healthy |
| Binding stale | Capability revision, schema digest, target availability, and parameter snapshot |
| Launch remains pending | Stored authority, readiness, capacity, and request expiry |
| Cancellation remains pending | Worker health, provider reachability, and reconciliation progress. The signal that stops the run's containers is dispatched to a worker; with none running, the intent is recorded but never delivered |
| A run ends as `TIMEOUT` | The provider's terminal status and logs. AIST no longer imposes a provider-silence timeout |
| A long scan loses its worker | Celery hard-limit or worker-loss logs, the saved provider `run_id`, the open execution lease, and reconciliation progress. See the task limit and reconnection procedure above |
| Import rejected | Report scan type, non-empty run identity, expected target binding, allowed source identities, size, and the registered finding schema. Descriptive run metadata does not reject an import; values AIST cannot interpret appear as absent |
| A pipeline shows no coverage or token figures | Whether the report described its run at all. A provider that reports nothing about the run imports normally and simply has nothing to show; nothing is missing on the AIST side |
| A pipeline reports inconsistent run accounting | The provider's own breakdown against the total it reported in the same report. The import, its tests, and its findings are unaffected, so treat this as a provider reporting defect |

# DAST integration

The DAST integration connects one AIST organization to an external DAST
gateway. It supports autonomous scans and manual result import without making
DAST part of the SAST analyzer fan-out.

## Responsibility boundary

| AIST owns | DAST owns |
|---|---|
| Organization access, project binding, launch admission, and pipeline history | Target policy, target-side execution, and provider progress |
| Encrypted integration credential and synchronized capability snapshot | Gateway authentication and the provider contract |
| Target-bound report validation, import, deduplication, finding review, and retention of what a report says about its run | Raw evidence, terminal result, report production, and the coverage and cost it reports |
| Relaying one authorized operator decision into a running scan's work queue | The work queue itself: its vocabulary, which actions exist on each item, who may send them, and what each one does |

The products do not share users, sessions, credentials, or a database. The DAST
gateway is an external HTTPS boundary, optionally reached through the VPN
selected on the DAST integration.

## Configure the integration

A DAST integration is platform-administered: a platform administrator performs
every step below. Organization Maintainers and Owners see the integration in
their integration list, marked as managed by the platform administrator, but
cannot change, validate, disable, or delete it. Launching is also a
[platform-administrator operation](../security/access-control-and-roles.md#platform-administrator-operations);
importing a result is not, see [manual result import](#manual-result-import).

1. Import the provider-generated onboarding bundle into the organization.
2. Select an organization VPN only when reaching the gateway requires that tunnel.
   A gateway reachable on the same private network uses a direct connection.
3. Validate gateway connectivity and credentials.
4. Wait for the provider's targets and capabilities to synchronize. A
   successful validation starts this automatically; see
   [catalog synchronization](#catalog-synchronization).
5. Bind an eligible target to one AIST project. A target that declares a
   repository-trigger requirement also needs a source identity for the
   binding; a target with no such requirement (a fixed-surface or
   declared-stand scenario) is bound without one, and the binding rejects a
   source identity if one is supplied.
6. For a target that requires a repository trigger, choose an explicit Git
   branch or commit and either create a reusable DAST launch configuration or
   submit a one-off launch. For a target with no repository requirement, the
   launch configuration or one-off launch carries no trigger version at all —
   there is nothing to choose.

Only one DAST integration is active for an organization at a time; disabled
records remain as history. The service token is write-only after import.

Because that token cannot be read back, changing the stored connection — gateway
URL, CA bundle, integrator identity, or fingerprint — requires a bundle that
carries the matching token. Rotating the token is the same operation: a
replacement bundle from the provider. The name and the VPN route can be changed
on their own, without a bundle.

Replacing the connection or moving the integration to a different route
revalidates it, so the integration is not ready again until the new probe
succeeds. A rename cannot change what a probe would reach, so a ready
integration stays ready through it.

## Catalog synchronization

Synchronization copies the provider's target catalog and capability snapshot
into AIST. It always runs in a background worker, never in the request that
asks for it. Three things start one:

- a successful validation, which reserves the synchronization in the same step
  that marks the integration ready, so a ready integration never exists without
  a synchronization completed or on its way;
- an administrative request to synchronize the integration;
- a periodic refresh that keeps a ready catalog inside the freshness window that
  launch [readiness](#readiness) requires.

The integration reports the state of its latest synchronization:

| State | Meaning |
|---|---|
| Idle | No synchronization has been requested since the integration was created or disabled |
| Pending | Requested and waiting for a worker |
| Running | A worker is fetching the catalog from the gateway |
| Succeeded | The catalog is current as of the recorded synchronization time |
| Failed | The latest attempt failed; its error code says why |
| Stalled | Pending or running for more than 30 minutes, so the attempt is presumed lost and a new one should be started |

Only the latest request counts. A newer request supersedes an older one, and a
superseded attempt that finishes late cannot change the result or the state of
the request that replaced it. The periodic refresh leaves a running attempt
alone for the same 30 minutes before reserving a replacement.

When the provider reports that the catalog is unchanged, synchronization still
succeeds and records that every available target was seen again, so a target's
last-seen time reflects the latest successful check rather than the latest
catalog change.

## Readiness

A launch is ready only when the integration is healthy, synchronized
capabilities are current, the project binding is enabled, the parameter set is
valid, and any selected VPN route is active and belongs to the same organization.
A private gateway address does not itself require a VPN. Direct access uses the
private CIDRs configured by the deployment operator, as described under
[Network and credentials](#network-and-credentials).

Readiness answers whether this binding can launch at all; it carries no separate
permission to launch without an operator. A binding an operator can start is a
binding a schedule can start.

The same readiness result is shown during configuration and checked again when
execution is admitted. A stale capability revision or changed provider schema
must be reviewed before the binding becomes ready again.

Launch parameters are deliberately secret-free. Provider or application scan
credentials remain with the DAST target; the synchronized parameter schema may
not introduce credential-shaped fields or secret defaults. The service token
and optional CA are loaded only at execution time from the integration.

## Autonomous execution

An authorized start enters the normal durable launch lifecycle; see
[how one autonomous run crosses the boundary](../product-architecture/README.md#how-one-autonomous-run-crosses-the-boundary)
for the full connector-to-gateway walkthrough with its diagram. After a worker
accepts the generic pipeline task, the shared execution runtime starts the DAST
connector container, which loads this integration's gateway URL and service
token and starts, observes, and can cancel the provider run. AIST retains
cancellation intent, pipeline state, and the final import decision throughout.

A DAST scan has no default duration limit in AIST. Provider silence is telemetry,
not a reason to terminate a run. Transport failures, a busy provider and its internal
errors are retried until the provider reports a terminal outcome or an operator
cancels the scan. A launch the provider refuses for good, such as an invalid request,
ends at once: the pipeline log gives the provider's reason, and so does the comment
on each finding of a refused re-test. SAST and DAST share
the configurable [execution task limit](../runbooks/deployment-and-recovery.md#execution-task-limits),
which defaults to unlimited; other background tasks retain their own limits.
See [DAST operations](../runbooks/dast-operations.md#what-ends-a-run) for recovery.

If Celery records a terminal task result while AIST holds a running provider
identity and an active execution lease, reconciliation republishes the execution.
The replacement resumes the same provider run from the saved log cursor and
renews the lease. An orphaned connector is removed without sending a stop request to the provider before the
replacement connects. A persisted operator cancellation still requests a provider
stop. A running state without a saved provider identity is not recovered this way:
AIST cannot establish which run it would resume.

The connector validates the run and correlation identities returned by the
gateway. When the provider reaches a terminal state, the execution runtime
atomically writes the report itself as `dast_result.json` in the pipeline's
standard durable analyzer output directory. AIST then persists the execution checkpoint
before it reads, validates, or imports that file. Connector credentials,
recovery state, outcome, and telemetry remain in the ephemeral execution
workspace.

AIST imports that file through the same report validator used for an operator
upload. The validator accepts only the DAST scan type, a flat findings array or per-repository
result sections, a
non-empty provider run identity, the target named by the selected binding, and
source revisions whose repository identities the binding allows. It also
enforces the report-size limit, and refuses a report or finding value the
platform cannot store — one longer than the column that stores it, or one
carrying a NUL. The refusal names every offending finding and field, so a
provider learns in one upload what it has to shorten. The registered importer
validates individual findings. A target mismatch, an unadvertised repository
identity, an oversized report, or an unstorable value fails before findings are
persisted.
[Reported run metadata](#reported-run-metadata) covers how descriptive values
are handled.

## Target onboarding boundary

Target onboarding is available only in the project editor at
`/aist-admin/aist/projects/`, on the **DAST** tab. Conversations, attachments,
proposal approval, catalog access and full binding reads and mutations use
`/aist-admin/api/v2/aist/` behind the administrative guard. The client portal selects
prepared targets through `/api/v2/aist/projects/<id>/dast-launch-options/`. Each
option carries only its selection id, display name, source repository and whether
a source repository is required. Provider schemas, defaults and binding parameters
remain administrative data.

Target onboarding uses the existing Django → PostgreSQL → Celery → DAST gateway
path. It does not create a pipeline or run an AI session inside AIST. All outbound
calls use `scoped_dast_gateway_client`, including its integration credentials,
TLS verification, endpoint policy and VPN routing.

| Responsibility | Owner |
|---|---|
| Project/integration selection and user authority | AIST's registered scoped querysets and named actions |
| Conversation, investigation, target policy, proposal and approval revision | DAST |
| Local project-to-provider conversation link and last validated display document | `DastTargetOnboarding` |
| An operator's delivery intent, exact request and delivery receipt | `DastTargetOnboardingCommand` |
| Broker delivery and recovery wakeups | Existing Celery workers and Beat |
| HTTP forms and presentation | Admin templates, the Ant Design X message list and reply field, the shared RJSF schema form with Ant Design controls, and TanStack Query for polling |
| Target catalog and project bindings | Existing capability synchronization and `dast_targets` validation/save service |

The browser renders provider fields and actions and sends operator input only to
AIST. It does not decide permissions or contact DAST or a model directly. The
server validates action availability, input schema, descriptor digest and approval
context. Existing background authorization also checks that a queued operation's
requester still has administrative authority; scoped personal tokens cannot enter
this flow.

The admin asset is built by the existing `client-ui` Vite pipeline in `admin-dast`
mode and loaded only on the project administration page. It does not mount the
React client portal. TanStack Query refreshes conversations and delivery receipts while
the editor is visible. Draft fields and chat input survive refreshes, and a changed
proposal clears its confirmation. A lost submission response retains the same
request identity for retry; the server outbox owns delivery and recovery.

The chat is built from the Ant Design X message list and reply field. It knows a
conversation, not onboarding: any agent job whose provider sends messages and an activity
can use it, and onboarding only maps its document to it. What the agent
says first in a report is part of the conversation; one expandable row below it lists all
the report's steps, with their number and, once settled, the report's duration. Existing
messages update in place, preserving reading position, expansion and unsent input: the chat
follows new messages only for a reader who is at its end, and always shows a message just sent.
A refused message returns to the reply field, before anything typed meanwhile. A message too long or too
deeply nested to format is shown whole as plain text, so no message takes the chat and its stop button away.
The provider supplies redacted progress through the existing conversation document.

A message the provider marks `unread` is shown as waiting. Once DAST has read it, the
work and the answer it leads to are placed below it. The line at the top of the reply
field shows the document's `activity`: DAST is working, for how long and on what, or the
operator's reply or decision is needed. The time and the current step appear only during a
turn, and a published, cancelled or deleted task has no line unless DAST offers its button. A document from an earlier
DAST carries neither: its messages stay in the order that DAST recorded them, and the line
is derived from a report still open or an offered stop action.

Release AIST before DAST: AIST reads documents from both DAST versions. An earlier AIST
refuses a newer document whose block kinds it does not know, and leaves out the markers and
the activity it does not know. A page that was open during the release needs a reload. AIST keeps
the last document of a settled task and does not read it again, so after the DAST release
ask for the current ones once from `manage.py shell`:

```python
from django.utils import timezone
from aist.models import DastTargetOnboarding
DastTargetOnboarding.objects.exclude(provider_task_id="").update(next_refresh_at=timezone.now())
```

Run the same after returning AIST to its previous version, once DAST is on the previous
version too.

Each task card has a delete control beside its status. The confirmation explains
that conversation history and attached inputs will be removed, while published
targets and project bindings remain. Confirming requests termination for active tasks. The card remains **Deleting…** until DAST confirms deletion.
`DELETE` on the existing admin task endpoint uses the same scoped command outbox,
authority checks and retry identity as other commands. A pending creation is
delivered first so its remote task can be stopped and deleted. An unsent local form
can be removed without contacting DAST. AIST erases its task and command records
only after confirmation; a network interruption retains the pending operation.
Native CLI session history on the runner remains subject to its configured retention
policy; deleting an onboarding task does not purge that history.

File actions open an Ant Design upload dialog. Before **Start investigation**,
attachments stay in the existing form draft alongside the entered fields; the
operator can add or remove them without creating a provider task. Submitting sends
the fields and selected files together. DAST admits the task to its existing worker
queue only after all initial resources are durably stored and the creation
transaction commits. Later attachments use the same upload dialog and the offered
conversation action. A failed submission retains the selection.

Resource types, field requirements and available references remain provider schema
data. DAST permits a hosted target to start from its address, with optional
additional context; available resource and credential references are supplied as
choices. AIST renders that schema without inventing identifiers or weakening
provider validation.

The local command record is an outbox, not a second investigation state machine.
Enqueue validates the displayed provider action and freezes its method, address and
body in that same outbox transaction. Delivery rechecks actor authority and sends
that exact request, including on retries; a newer provider document cannot rewrite
an operator's queued decision. DAST owns the final concurrency check and refuses
stale approvals. Conversation appends and settings changes use the concurrency
rules advertised by DAST, without AIST interpreting provider revision fields.
It distinguishes pending delivery, acceptance and refusal. Provider state and
documents are snapshots; AIST does not infer whether authentication, fixture
coverage or floor checks are sufficient. DAST supplies the form, offered action,
approval context and refresh cadence.

The provider may make the hosted address optional for a desktop application or
mobile artifact. AIST follows the supplied schema instead of requiring a URL itself.
Missing source, artifact or runtime access is resolved in the same conversation.
The provider also supplies an action for updating investigation settings, including
account registration and whether to create a project binding. Changes travel through
the same outbox as replies and invalidate any earlier DAST proposal approval.

AWS is optional. AIST does not require a cloud profile at creation or infer a global
failure from unavailable AWS context. The provider may offer approval with explicit
coverage limitations; the operator still confirms that exact proposal. Independent
investigation continues, while cloud-dependent requirements remain visible. This
does not override an existing scan's AWS access policy.

The provider can return build/provisioning receipts and exact proposed floor/exploration
rows as ordinary descriptor tables. Optional `after_block` and `collapsed` presentation
fields place a continuation beside its conversation and fold less frequent resource
forms. The first action placed after the conversation that is neither prominent nor
collapsed, takes no input and asks for no confirmation is a button in the activity line,
such as the one that stops the work under way; a message the provider marks `stopped` is shown as such, and the reply field
takes its hint from `ui:placeholder`. File actions can declare a form field that
receives the selected file's name.
These remain generic presentation features; they do not encode DAST target policy.

Attachments use the same scoped API and durable command outbox. Initial multipart
input contains command metadata and ordered files. The outbox freezes the encoded
body and its content type; delivery streams these exact bytes through the existing
gateway client on every retry. Single-file conversation actions retain their offered
transport. Content hashes participate in retry identity. Private
uploads are not registered as downloadable DefectDojo attachments and are removed
after confirmed delivery or refusal. The existing reconciler retries cleanup if a
worker stopped after recording delivery. A credential attachment is an opaque private
resource to AIST: DAST imports it into the existing external credential file on its
host and returns references. Onboarding uses the host runner's existing credentials;
they do not need to be uploaded again.

Kali Linux is the supported DAST scanner host. DAST owns deployment; AIST does not
provide an operating-system selector. The deployment preflight checks the Debian OS
family, and the gateway container uses a Debian base; these are not Kali-only enforcement. Target artifact platforms and isolated toolchain images are separate inputs.
DAST owns
recipes, execution profiles, artifact provenance, account/fixture preparation and
readiness evidence. AIST renders their requirements, progress and offered actions
through the same descriptor; it does not interpret SDKs, select a hypervisor or
launch a second build scheduler. A successful build must remain distinguishable
from installation, application launch and verified authenticated access.

The existing SAST builder has a different trust boundary: it receives the worker's
Docker socket, as documented in [pipeline execution runtime](../architecture/sast-pipeline-runtime.md).
It is not implicitly reused as a DAST sandbox. A future resource intake may import
an explicitly selected immutable build artifact with provenance. Project build
environment secrets and source workspaces are not transferred wholesale. DAST's
execution-network profile is also independent of the VPN carrying AIST's gateway
requests. Full research, mailbox provisioning, device execution and scan-preparation
handoff still require end-to-end verification.

`PipelineLaunchRequest` remains the owner of **scan admission**: its dispatcher
requires an execution driver, pipeline, capacity lease and launch configuration.
An onboarding message has none of those resources. The run-queue proxy likewise
addresses an existing run and retains command responses only temporarily. Neither
is used as a substitute for durable onboarding delivery.

Admission validates the displayed DAST affordance and freezes the method, address,
body and request identity. Every transmission, including an ambiguous retry, uses
that same request; DAST owns revision/conflict checks. The worker reloads current
administrative actor and integration state after connection setup and revalidates authority
immediately before sending through the shared project-operation helper. Browser
retries retain the original decision across descriptor refreshes. New create/command
writes use the configurable `DD_AIST_DAST_ONBOARDING_WRITE_THROTTLE_RATE` admission
budget; task and receipt polling do not consume it.
The browser never supplies a gateway address. Task and receipt reads pass through
the central resource policy registry.

Publication receipts identify the approving request, proposal digest, target
revision and binding parameters shown during review. AIST accepts a receipt for
binding recovery only when it matches an accepted command in that conversation
and its operator still has the required project/integration authority. It refreshes
the ordinary catalog through capability synchronization, then uses the same binding
service as the administrative binding API. The service validates the current capability
and parameter schema under the integration lock. Catalog refresh and integration
retirement take locks in the same integration-before-state order.

A catalog outage leaves a published target awaiting local binding recovery; it
does not trigger another publication or a scan. Completion records prevent retries
from recreating bindings an operator deliberately deleted. Existing binding settings
are preserved, including a disabled binding. The UI refreshes its existing catalog
and binding queries when recovery completes. A scan still needs its ordinary launch
request and admission checks.

## The run's work queue

While a DAST run exists, the work it still owes can be read — and, with the
right gateway permission, steered — from the administrative AIST pipeline page
(superusers only). Queue reads, refreshes, commands and command outcomes also live under
`/aist-admin/api/v2/aist/`; scoped personal access tokens cannot access them.
It lists the job currently holding a claim, the jobs waiting
behind it, the results the run has yet to record, any operator hold, and the
leads the run declined to admit.

A queue is addressed by the provider's own run identity, and AIST records that
identity as soon as the connector reports the provider has accepted the run —
not when the run ends. A scan can therefore be watched and steered while it is
still going. A run that has started but has not been accepted yet has nothing to
address, and the block says what it is waiting for rather than vanishing. A
finished pipeline that never recorded a run identity gets no block at all.

AIST holds no DAST vocabulary of its own here. The gateway publishes a
descriptor for the run, and that descriptor carries the wording of every
status, wait reason, phase, and agent contract, the generic icon that stands
for each one, the catalog of actions and what each one does, the fields each
action takes, and how often the gateway wants to be asked. Each queue row
carries what may be done to that row. AIST renders what arrives: an identifier
the descriptor does not define is shown as it arrived, and a form control this
AIST version has no renderer for is shown read-only. A status, an action, or an
editable field added on the DAST side therefore reaches the operator without an
AIST release.

The provider's contract for this surface is maintained with the DAST product
rather than here, as `contracts/dast-integration.openapi.json` with a worked
example per kind of target — a finished run among them — under
`contracts/examples/queue/`. Addresses inside the payload are relative to the
gateway's own `/integrations/v2/` prefix.

### Queue presentation

The pipeline page mounts an isolated React view built with Ant Design and ECharts;
it does not mount the client portal or create another queue API. Cards retain the
row's fields, results, offered commands and any supplied history. A parent link
opens the parent when it is present in the received snapshot.

A row may carry `presentation.sections`: titled blocks of labelled facts, some under
a heading, which the card shows in the order received. The provider words every title,
heading and label, and the counts beside headings are its own; AIST does not know what
a section is about. A fact may link to other rows, and a link to a row outside the
received snapshot is shown as text. A record of a section that cannot be read is left out,
and the worker log says how many of its kind were and why; the rest of the card stays.

When the provider supplies a presentation document, it defines the ordered phase
summaries, remaining work, current items, work collections, result badges and
absolute metric series. Local filters select the provider's declared memberships;
they do not recalculate phase totals. Current items in the snapshot remain visible
above those filters. Technical work is hidden by default only when the provider
declares that default collection. Input/output and cache charts render the supplied
series and update with the snapshot even when the command revision is unchanged.
DAST publishes those samples from its execution host through its existing usage
report; neither AIST nor the DAST gateway needs the host’s private transcripts.

Token figures come from the provider too; the view displays them without computing any:

| Provider figure | How the view shows it |
|---|---|
| A job row's tokens: its total and the parts taken by accepted, discarded, and still-running attempts | A token column with the total and the discarded part beside it, over a bar that splits that row's own total into its accepted, running, and discarded parts. Bars share no scale across rows, so bar length does not compare one job's spend with another's |
| A phase's and the run's spend measures, as the provider labels them | Token figures are read-only. A measure that counts jobs, such as retried or unaccepted jobs, selects those rows through the provider's declared membership, like the phase's other counts |
| A phase's measure of work the run ended without finishing | Shown beside remaining work and selects those rows the same way |
| A job's sessions, each with its outcome | An attempts list in the job's detail, each attempt with its call count and its outcome worded from the provider's vocabulary. An attempt expands to that session's usage, laid out as the metric series the presentation document declares for the job's phase; when that phase is not among the presentation's phases or declares no metric series, the attempts are listed but cannot expand. Usage that no series of the phase names is not shown in the expanded attempt |

DAST computes these summaries on each fresh read. Jobs and phases can change during
execution: remaining work describes what is known now, and can increase when a job
discovers more work. AIST follows provider-issued continuations to retrieve a complete
read while that workflow continues. A delayed refresh cannot replace a snapshot
that another refresh has already published. It does not reconstruct the queue or calculate
business totals. The next refresh starts a fresh provider read. There is no new AIST
metrics or phase API.

AIST's server does two things to the rows of the stored snapshot, and neither changes
a figure or a total: it gives each row a title, and it orders the rows when asked. A
row's title is its queue item, else its objective, else its identifier; the table
and the job's detail show the row under that title. The queue read endpoint accepts
an `ordering` of `job`, `status`, `phase`, `attempt`, or `tokens`, prefixed with `-`
for descending order; any other value is refused. `job` orders by title, status and
phase follow the order in which the provider's vocabulary lists them rather than an
alphabet, and `tokens` uses the row's provider total. Rows with no value for the
column — including a status or phase the vocabulary does not list — follow every row
that has one in either direction. Rows that tie keep the provider's order, which is
also the order when none is requested.

The view then selects among the rows it receives — by the provider's declared
memberships and by a free-text search over each row's contents — without reordering
them. A header click only asks the server for the next `ordering`; the view never
sorts rows itself.

These summaries depend on provider support. Without them, the page explicitly
reports missing phase and token information and retains the ordinary rows and
commands. A token figure, spend measure, or attempt list the provider does not send
is shown as "—" or left out. AIST does not estimate remaining work or token usage from logs, reports
or the visible subset. An older provider without read continuations can still return a
partial page; this is labelled with the received and reported row counts. A completed
read includes parents and active jobs beyond the first page. An expired continuation
leaves the previous read visible until a fresh read completes.

### The page never reaches the gateway

Gateway requests run in background workers, using a direct connection or the
integration's selected VPN sidecar. The page renders the last queue a worker
stored for this pipeline, and a command is handed to a worker to send. That stored queue
belongs to the pipeline, so it stays readable as the record of a finished run
even once the gateway no longer serves it.

### What the gateway has to grant

Queue access is granted per integrator on the DAST side, and nothing is granted
by default:

| Gateway capability | What it allows |
|---|---|
| `queue:read` | Reading the run's descriptor and its queue |
| `queue:control` | Pausing, resuming, cancelling, delaying, editing, or admitting work |
| `run:annotate` | Recording an operator note against a row |

An integrator that holds none of them has no queue to show, and the block says
so in one quiet line rather than reporting a fault. An integrator that holds
only `queue:read` is served rows with no controls; the block states that it is
read-only and names what the integration does hold. Granting these capabilities
is a deployment step on the DAST side.

### Two states, read separately

A queue page carries two states that answer different questions. The queue's own
state — active, pausing, or paused — is about operator holds. The run's
lifecycle is separate, and a finished run whose queue nobody paused still
reports that queue as active. The block therefore leads with the run's own
lifecycle, and it is the page, not AIST, that says whether anything in that
queue may still be changed.

A finished run is read once and never polled again; its queue is a record of
what the run did, not something that will move. Whether such a page still offers
any control is the gateway's answer, and in practice the one it keeps offering
is releasing an operator hold. A command on a finished run is the exception: its
queue is read again until a read that began after the command's answer is stored.

### Cadence, freshness, and cost

How often to ask is the gateway's decision. The descriptor carries the interval
— one minute today. While its tab is visible, the block re-reads the stored
queue every few seconds, which reaches no gateway. When that queue is older than
the interval, a worker is asked for a fresh one and the block says a read is on
its way while it keeps showing what it already has; when the read does not come,
it says the gateway has not been re-read. **Refresh** asks for that read at once
instead of waiting for the interval; it is still a worker that goes to the
gateway.

Upstream this costs one read per interval however many pipeline pages are open,
because they all render the same stored queue and a stale one asks for at most
one refresh in a short window. The worker asks conditionally, so a queue that
has not moved costs no page at all. A read that fails leaves the previous queue
in place with its own age on it rather than emptying the block over one bad
call. A command is followed by a fresh read, so what the operator sees next
reports what the command actually did.

**Refresh** and commands share one rate limit per user, because each reaches the
gateway on demand. When it is reached, the block says why the Refresh was not
accepted and keeps updating by itself, and a command sent meanwhile is reported
as not sent. Reading the stored queue, a sort included, is not rate limited.

Collecting a command's answer is not rate limited either: it reads what the
worker left behind, and the commands it is collected for are themselves bounded.

### What an operator may send

An operator names an action and the row it applies to, and fills in the fields
that action declared. Nothing else about the outbound request comes from the
browser. The worker that sends it re-reads the row from the gateway, takes the
method and the address from the affordance the gateway published for it, drops
every field that action did not declare writable, and refuses a form field that
asks for a credential — the queue has no business collecting one. An action a
row does not advertise has no address, so an action this integrator was never
granted stays unreachable.

Each command carries the queue revision the operator decided against and an
identifier for the decision itself. A run that has moved on refuses the command
instead of applying it to a queue the operator never saw, and an identical retry
returns the first receipt instead of applying twice.

Because a worker is what reaches the gateway, the command is accepted before it
is sent: AIST confirms it holds the decision, and the gateway's answer arrives
afterwards under that same identifier, left where the process serving the page
can collect it — see
[runtime deployment](../architecture/runtime-deployment.md#state-and-queued-work).
Each command sent keeps its own labelled answer on the page, across automatic
refreshes, until the operator dismisses it or leaves the page. A refusal is shown as the gateway wrote it, including which field was at fault
and what that field allows. An answer is collectable only by the operator who
sent it, and only for a while — and not at all while that shared store is
unreachable, although the command itself was still sent. After that the queue
itself is the record.

The endpoints behind the block are platform-administrator API, like stopping a
pipeline: they admit only platform administrators, then resolve the run with
project read access to read a queue and project-operate permission to refresh or
command one. See
[access control and roles](../security/access-control-and-roles.md).

### When part of a payload cannot be read

AIST knows the envelope of a queue page — which fields a row has, and whether
each one reads as text, a list, a count, or a nested record — because it lays
the page out. It does not know what the gateway puts in those fields, so it
states no format and no length a value has to match. What bounds the payload is
the response itself: a worker refuses a queue page larger than 2 MiB before
parsing any of it. Additive display members survive normalization and storage;
known identity, command and outbound-address checks still apply. Within that page every size is a matter of what the block
can show rather than what the gateway is allowed to send, and a failure is made
to cost the smallest thing it can.

| What arrives | What it costs |
|---|---|
| A value longer, or a list fuller, than the block shows | The excess only; the row is listed, cut to fit. A field the gateway has no value for reads as absent |
| One result, action or card-section record on a row that this build cannot read, or an action it will not send | That record only; the row keeps the others |
| A row's `tokens` that is not an object giving every part (`total`, `accepted`, `discarded`, `running`) as a non-negative whole number | That figure only; the row is listed with no token figure, shown as "—" and ordered with the rows that have none |
| A row this build cannot read | That row. It still counts in the run's totals, and the block names the rows it is not listing |
| More rows than one page holds | The rows past the limit; the run's own total still reports everything it owes |
| A page envelope with no usable revision | The whole page, because the revision is what a command is decided against |

## Re-testing findings

AIST can start a DAST run that checks known findings instead of searching for new
ones; [Finding re-test](../product/finding-retest.md) describes what a person
sees. The start command then carries, for each finding, the identifier DAST
published it under, the addresses the requester named, if any, and the
requester's note. DAST reads the finding from its own records by that
identifier and refuses one it does not hold.

The report of such a run answers in a `retests` list beside `findings`: an
answer has the finding's identifier, a status, an explanation, and what was seen
at each address that was checked. AIST refuses a report whose answers cannot be
read. It applies the answers in the transaction that finalizes the import, so an
answer is recorded once. DAST knows nothing about AIST's statuses, tags, or
comments.

A preview is asked by a worker, since the web process does not reach the
gateway. Its result is collected under the request's identifier, as for the
[work queue](#what-an-operator-may-send). DAST answers where each finding can be
checked, which environments the target declares, and which of them is production.

## Manual result import

A DAST result produced outside AIST can be imported without contacting the
gateway. A user with project-operate permission selects an enabled binding,
uploads the report the provider exported, reviews its validation preview, and
confirms the import.

The uploaded file is the exported report itself — the one artifact the provider
writes for a person to carry. Nothing has to be wrapped around it: the run, the
stand, and the source revisions it was produced from are all stated inside the
report, and a wrapper could only repeat them or vouch for itself. Every check the
autonomous path makes about a report is made here too, by the same validation, and
what the binding knows — its target and the repositories it accepts — is enforced
against the upload.

For a binding whose target requires a repository trigger, AIST resolves the
effective Git hash from the validated report entry whose repository identity
matches the selected binding; it does not accept a separate client-supplied
revision, and a report with no matching entry is rejected. For a binding whose
target has no repository requirement, no repository identity is expected in the
report, and the results attach to the version standing for the target itself —
see [pipeline execution](../product/pipeline-execution.md).
Confirmation creates an import pipeline and applies the same result validation
and finding lifecycle used by an autonomous result.

## Reports covering several repositories

A deployed target may contain several repositories. Its report can carry a
`results` array in place of the flat `findings` array. Each section names its
`repository`, may describe its `version`, and carries its own `findings` array.
Repository keys must be non-blank and unique across sections. A report cannot
carry both forms at once. Source revisions remain in
`dast_run_metadata.source_commits`; a section's descriptive version does not
choose the Git revision to which findings attach.

For example, the content of a report for two repositories has this shape,
alongside its usual run metadata:

```json
{
  "name": "DAST",
  "type": "DAST Autonomous Scan",
  "results": [
    {"repository": "nx", "version": "nx@155f8d82", "findings": []},
    {"repository": "cloud_portal", "version": "cloud_portal@5db4fd5d", "findings": []}
  ]
}
```

AIST resolves each section against enabled project bindings of the same target
in the same organization. Exactly one matching source-repository key, together
with a reported source commit, routes the section to that binding's project and
commit version. A missing or disabled binding, an ambiguous match, or a missing
source commit keeps the section in the launching project on that project's
resolved version. Configuration gaps therefore do not discard findings. The
existing flat format still imports entirely into the launching project.

The import preview shows each repository, finding count, destination project,
source commit, and any fallback reason. Preview requires read access to every
destination; confirmation requires project-operate permission for every
destination. An inaccessible destination rejects the request without revealing
its identity. The worker checks authority for additional destination projects
again before writing results, including for autonomous runs.

All sections pass through the same importer in one transaction. An error in any
section rolls back the whole import. One pipeline remains in the launching
project, owns the run's duration and cost, and links all imported tests. Each
project's findings attach to its own version. The destination binding is saved
with each test, so its findings can be compared against that project's history
regardless of which project launched the run. See
[canonical deduplication](../aist-canonical-dedupe.md) for namespace and matching
rules.

Redelivery to a finalized pipeline returns its saved destinations without
importing again or recalculating routes. Uploading the same file again through
the same launch binding reuses the active or successfully imported pipeline.
An attempt that ended before importing results can be retried. A changed report
cannot replace a report already finalized on a pipeline.

## Reported run metadata

Besides its findings, a report may describe the run that produced them. AIST
stores accepted metadata against the pipeline for autonomous runs and operator
uploads alike. The import preview and pipeline list show coverage counters. The
client `dast-coverage` API carries run context and the accepted inventory. Token
accounting and operator diagnostics are available only through the administrative
`/aist-admin/api/v2/aist/pipelines/<id>/dast-run/` API. The administrative pipeline
page displays accepted-report token counters and phase/agent breakdowns, including
for manually imported reports.

| Report data | Stored and exposed by AIST |
|---|---|
| Run identity and context: target, run, stand, descriptors, and timestamps | Stored with the pipeline; identity is also used for binding and delivery checks, while context is returned by the detail API |
| Coverage counts and analysed/beyond-plan names | Headline counts appear in the preview and pipeline list; names and derived duration/overshoot appear in the detail API |
| Agent token totals and per-phase/per-agent breakdowns | Stored and displayed in the administrative pipeline page and returned only by the administrative detail API. Client summaries and import previews omit accounting. Thinking tokens remain separate because the provider already includes them in output |
| Per-job token breakdown (`by_job`): each job's purpose, contract, phase, status, checks, attempt counts, and the tokens of its sessions, charged to three attempt buckets by how the job's ledger answered each attempt: `accepted`, `running` for an attempt the job still held when the report was written, and `discarded` for every other answer | Stored as one entry per job, identified by its job id, and returned by the detail API with a total for each attempt bucket. It is a separate cut of the spend and is not compared against the run total. An absent field, an empty label, and an empty attempt bucket are omitted; an empty check list is kept, because it means the job ran no checks. A job entry that AIST cannot read withholds the whole per-job breakdown: a value of the wrong type, including an empty value of another type, a negative count, an empty check name, an attempt bucket that carries a phase `name` or an `agents` count, or an attempt bucket with no token counter AIST reads. The totals, the other breakdowns, and the findings are unaffected |
| Provider `economy`: tokens per check, total tokens, checks, commands, waits, artifact reads, and contract reads | Recognized non-negative counters are stored as provider measurements without AIST recomputation. The detail API returns the stored `tokens` counter under the unambiguous name `total_tokens` |
| Delivery quality, audit state, and finding completeness | Stored with the pipeline and returned by the summary and detail APIs |
| Operator actions and excluded-finding diagnostics | Stored with the pipeline and returned by the administrative detail API. An exclusion normally carries equal `finding_ref` and `check_id`; `CHECK_PROVENANCE_INVALID` may be identity-free when the producer could not establish that identity safely |

Coverage may use a provider-defined unit such as an endpoint. A run can analyse
more than it planned, so a planned figure below the analysed figure is a normal
result, not a contradiction.

Every descriptive field at every level is optional, including the two
descriptions themselves. Absence, an empty string, and a value AIST cannot
interpret all become an absent value in the corresponding metadata column; none
of them prevents finding import. A derived number — a total, a duration, or a
beyond-plan count — is withheld unless everything it needs was understood.
Empty strings, lists, and objects in optional descriptive blocks have the same
stored meaning as an omitted value: `NULL`. Within a per-job breakdown, an empty
`checks` list is preserved because it records that the job ran no checks.

These figures are the provider's account of its own run. AIST stores them and
shows where they disagree with themselves; it does not re-measure them. The
single report-size limit bounds the complete input, including these descriptions.

### How a report's description is judged

| What the report carries | What AIST does |
|---|---|
| A descriptive value AIST cannot interpret: the wrong type, an empty string, list, or object, or a negative count | Stores `NULL` for the affected metadata value and imports the findings normally |
| An unrecognized report-envelope or run-metadata field | Reads past it and imports the report normally; recognized metadata fields are stored |
| An unrecognized field on an individual finding | Rejects the import instead of silently discarding finding data |
| A breakdown that is well formed but does not add up to its own reported total | Accepts it and marks the run's accounting as inconsistent, so the pipeline shows the disagreement. The findings are unaffected |

The tolerant metadata row is deliberate. A provider that has learned a new field is a newer
provider, not a broken one, and a report full of real findings should not be lost
over a description AIST has nowhere to put. It applies only to descriptive
material that no decision is made on; a finding that omits something the platform
requires is still refused.

The fields AIST acts on remain strict: the scan type selects the importer, the
run identity supports idempotent delivery, the target binds the file to the
selected project binding, and source-commit keys stay inside that binding's
repository set. Extra report-envelope fields and descriptive metadata do not
make authorization or attachment decisions and therefore do not reject the
report.

## Network and credentials

A gateway reachable from AIST uses a direct connection. If a tunnel is needed,
select the VPN attached to the DAST integration; project and SCM VPN configuration
does not substitute for it.

Set `AIST_DAST_ALLOWED_PRIVATE_NETWORKS` in the deployment `.env` to a
comma-separated list of CIDRs covering the gateway addresses. Prefer the
smallest required subnets, or individual `/32` and `/128` addresses. There are
no default private networks: an empty value denies direct private destinations.
Compose passes this setting to AIST, and the worker passes the same value to
the connector. Standalone DAST execution reads the same environment variable.
An invalid CIDR is a configuration error. Public unicast destinations remain
available; loopback, link-local, multicast, unspecified and reserved addresses
remain forbidden even if included in a configured CIDR.

Every gateway URL must be an absolute HTTPS URL with no credentials, query, or
fragment, on port 443 or 8443. Configuration validation and the connector
runtime enforce the same allowlist, so an integration on either port validates
and launches consistently. How far the destination address can be checked
depends on which side resolves it for the connection that follows:

- An address literal needs no lookup, so the address checked is the address used.
  It must be public or belong to a configured private CIDR. Loopback, link-local, and other special-purpose
  addresses are never accepted.
- A name on a direct connection must resolve entirely to permitted addresses.
  The client pins the connection to an approved address while retaining the
  gateway hostname for TLS verification and HTTP authority.
- A name on a VPN-routed connection is resolved inside the tunnel, by the proxy
  that opens the connection. The platform cannot confirm that address from
  outside the tunnel: a VPN-internal name usually has no answer there, and an
  answer that does exist describes a different lookup than the connection makes.

For a routed name, then, the VPN route attached to the integration is what bounds
where the connection can land; give the route no more reach than the gateway
needs. The platform still refuses a routed name that it can already see resolves
to a loopback, link-local, or other special-purpose address. That is an early
rejection of an obvious misconfiguration, not a guarantee about the address the
connection finally uses.

A routed name that cannot be looked up at all is a different case from one that
resolves somewhere forbidden. Inside a tunnel that is still settling there may be
no answer yet, and no answer is not a policy violation — the attempt proceeds and
the connection itself is retried. What bounds the destination in that case is
still the route and the port allowlist, neither of which depends on a lookup.

A rejected destination fails before any connection is attempted. A failure of the
TLS handshake itself — an untrusted certificate, or a name the gateway will not
serve — is reported separately from an unreachable gateway, so the two are not
diagnosed as the same fault.

The service token and optional custom CA are loaded from the organization
integration when the connector starts. They are not launch parameters or
general broker payloads.

## Disable and teardown

Disabling an integration is the normal reversible stop. It prevents new DAST
admission, invalidates in-flight validation and synchronization work, and
disables its schedules while preserving targets, bindings, presets, pipelines,
findings, and onboarding history.

Deletion is a separate quiescent teardown. It is available only after disable
and only when no launch or execution remains active. Teardown removes DAST
targets, bindings, presets, schedules, and queue-control records, but retains
pipeline and finding history. This separation prevents a UI delete action from
silently removing the durable state required to recover active work.

Use the [DAST operations runbook](../runbooks/dast-operations.md) for API
examples, cancellation, recovery, contract promotion, and token rotation. Use
the [staging compatibility canary](../runbooks/dast-staging-canary.md) before a
provider contract or deployment change is promoted.

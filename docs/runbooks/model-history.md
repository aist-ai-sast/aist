# Read and operate model history

This runbook is for operators investigating who changed AIST configuration or
persisted execution state. AIST uses PostgreSQL triggers managed by
django-pghistory. It adds no history API or application screen. Database readers
must be trusted operators; direct SQL does not enforce application organization
permissions.

## Enable recording

Deploy the application and run the normal initializer migrations before
accepting writes or starting workers with the new code. Migration
`0073_model_history` creates AIST event tables and their triggers. Test the
migration against a copy of the deployment database first: installing triggers
requires locks on the source tables, so active transactions can delay deployment.

Keep `DD_ENABLE_AUDITLOG=True` in the web, initializer and worker configuration.
The existing platform trigger configuration enables or disables registered
triggers together. Disabling it also disables AIST recording and append-only
guards. Registering event models is unconditional so this flag does not change
the migration graph.

Inspect trigger installation and enabled state using the existing command:

```bash
docker compose exec uwsgi python manage.py pgtrigger ls
```

New events start when the migration installs the triggers. There is no automatic
backfill, and earlier changes cannot be reconstructed. An object that predates
recording has no initial snapshot until its first tracked change; its first
update records the resulting state, not the unknown previous state.

## What is recorded

| Domain | Event models in the `aist` app |
|---|---|
| Organization and projects | `OrganizationEvent`, `AISTProjectEvent`, `AISTProjectVersionEvent`, `AISTProjectScriptEvent` |
| Execution | `AISTPipelineEvent`, `PipelineLaunchRequestEvent`, `DastProjectBindingEvent`, `DastTestBindingEvent` |
| Integrations and VPN | `OrgIntegrationEvent`, `ProjectIntegrationOverrideEvent`, `OrgIntegrationVPNSecretEvent`, `OrgIntegrationBuildEnvVarEvent` |
| Work items | `WorkItemProviderEvent`, `TicketCreationSettingsEvent`, `WorkItemLinkEvent` |
| Saved launches | `AISTProjectLaunchConfigEvent`, `AISTLaunchConfigActionEvent`, `LaunchScheduleEvent` |
| Relations | `PipelineTestMembershipEvent`, `VersionFindingMembershipEvent` |

Each event has `pgh_id`, `pgh_created_at`, `pgh_label`, `pgh_obj_id`,
`pgh_context_id`, `pgh_context` and the selected source fields. Table names follow
the standard Django convention, for example `aist_orgintegrationevent`.

The labels `insert`, `update` and `delete` record snapshots of selected fields.
Updates record the new row; deletions record the last row before deletion.
History references do not cascade away when source objects are deleted. Bulk
creates, queryset updates, relation add/remove/clear and SQL row mutations also
fire the installed triggers. Rolled-back mutations leave no events.

Credential columns are absent from event tables: integration secrets, provider
tokens, build environment values and all encrypted VPN fields. Their database
changes produce `credentials_written` events containing identity and context,
without old or new credentials. This label means the stored credential column
changed. Encryption uses randomized ciphertext, so saving an unchanged
plaintext can also produce this event. Changing ordinary fields and credentials
together can produce both an `update` and a `credentials_written` event.

Snapshots use explicit field allowlists. Credential-capable JSON settings are
not copied: project profiles, integration configuration and overrides, provider
configuration, launch parameters/actions, DAST binding parameters and generic
organization/version metadata. Native conditional events identify the changed
field, for example `config_changed`, `params_changed`, `profile_changed` or
`metadata_changed`, together with its actor. Their old/new contents cannot be
reconstructed from history. Script bodies similarly produce `content_changed`;
script snapshots retain the hash and build image.

Pipeline launch payloads and AI responses, sync errors, task identifiers and
routine scheduler/timestamp bookkeeping are omitted entirely. Typed non-secret
fields, including status, names, object references and ticket priorities, retain
their values. History does not sanitize arbitrary text in these fields; put
credentials only in their dedicated secret fields.

## Identify the actor

`pgh_context` is a JSON snapshot taken at the event, rather than a foreign key to
a mutable context record. `pgh_context_id` correlates events from the same
pghistory context. HTTP context includes the authenticated user ID in `user`
and the request path in `url`. The existing middleware updates the actor after
DRF authentication, including personal access tokens. A token action identifies
the token's owner; it does not record which individual token was used.

Dispatched AIST tasks use the actor propagated by the platform Celery base and
record `source: celery`, `task_name` and `task_id`. Scheduled jobs without an
initiator have `user: null`. A service-authenticated callback identifies the
service account making the callback, not necessarily the human who originally
launched the pipeline. Direct synchronous task calls retain the surrounding
context when one exists.

Queued launches retain their `requester` and authority references in
`PipelineLaunchRequestEvent`, including after removal from the queue. Use these
to identify the original requester when pipeline creation or later transitions
are performed by the dispatcher.

SQL writes and shell operations outside a pghistory context still generate
events, but cannot identify an application user. In a trusted maintenance shell,
use the library's context manager explicitly:

```python
import pghistory
from aist.models import AISTProjectLaunchConfig

with pghistory.context(user=operator_user_id, source="maintenance"):
    AISTProjectLaunchConfig.objects.filter(pk=config_id).update(is_default=False)
```

This is committed model-change history. It does not record reads, denied
requests, unsuccessful attempts, or an external action that changes no tracked
row. Existing organization-membership history remains separate.

## Read events

Use the event model's normal Django queryset, including after the source object
has been deleted:

```python
from django.apps import apps

IntegrationEvent = apps.get_model("aist", "OrgIntegrationEvent")
events = IntegrationEvent.objects.filter(
    organization_id=organization_id, pgh_obj_id=integration_id,
).order_by("pgh_id")
```

The equivalent parameterized SQL for an integration is:

```sql
SELECT pgh_id, pgh_created_at, pgh_label,
       pgh_context ->> 'user' AS actor_user_id,
       pgh_context ->> 'url' AS request_path,
       pgh_context ->> 'task_name' AS task_name,
       name, is_active, vpn_integration_id
FROM aist_orgintegrationevent
WHERE organization_id = %s AND pgh_obj_id = %s
ORDER BY pgh_id;
```

Bind parameters through the database client. Compare consecutive snapshots to
see old and new field values. Use `pgh_id` to order events for an object; a
transaction can give several events the same timestamp. Object/time indexes
support these queries. The native `pghistory.models.Events` aggregation is also
available, but queries across every event table can be more expensive.

## Retention and protection

AIST history has native pghistory `append_only` protection: ordinary SQL or ORM
updates and deletes on event rows fail while the protection triggers are
enabled. This is not tamper-proof storage against database administrators:
privileged operators can disable triggers or truncate tables. Restrict database
credentials and preserve independent backups as part of the deployment's trust
boundary.

The platform's periodic cleanup covers its own event tables. It does not expire
AIST history. No automatic AIST retention policy or separate cleanup command is
installed.

For approved maintenance, use native pgtrigger and Django ORM operations in a
trusted shell. Back up the data and agree the cutoff first. For example, inspect
and then remove a bounded batch from one event table:

```python
import pgtrigger
from django.apps import apps

IntegrationEvent = apps.get_model("aist", "OrgIntegrationEvent")
expired = IntegrationEvent.objects.filter(pgh_created_at__lt=approved_cutoff)
expired.count()  # Inspect before proceeding.
batch_ids = list(expired.order_by("pgh_id").values_list("pgh_id", flat=True)[:1000])
with pgtrigger.ignore("aist.OrgIntegrationEvent:append_only"):
    IntegrationEvent.objects.filter(pgh_id__in=batch_ids).delete()
```

The ignore context bypasses only the named table's guard and normal protection
resumes afterwards. Repeat only for the approved tables and batches. Expired
snapshots are permanently removed, including any baseline needed to compare the
oldest retained event.

Do not reverse the history migration to temporarily stop recording: reversing
it drops the event tables and their contents. Back up history before any rollback
that removes the schema.

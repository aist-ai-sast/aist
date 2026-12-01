# Jira integration

Jira is a work-item provider. It links findings to Jira issues and can refresh
their title and status; it is not an SCM source.

## Configure Jira

Create a Jira work-item provider with the instance base URL and a token:

- **Jira Cloud:** supply the account email and an Atlassian API token. AIST uses
  email-and-token authentication.
- **Jira Data Center or Server:** omit the account email and supply a personal
  access token. AIST uses bearer-token authentication.

Attach an organization VPN when the Jira instance is available only on a
private network. Enable synchronization to allow recurring status refresh.

## Link and refresh issues

Create a link from a finding using the Jira key or URL. AIST queues an initial
refresh and later refreshes links for active providers with synchronization
enabled.

| Jira status category | AIST category |
|---|---|
| New | Open |
| Indeterminate | In progress |
| Done | Done |
| Unrecognized | Unknown |

Jira does not provide a separate cancelled status category through this mapping.
Ticket state remains remediation context and cannot close the AIST finding or
accept its risk. See [work-item links](../product/work-item-links.md).

## Create tickets for findings

A Jira provider can file a ticket for each new finding when a pipeline of its
organization finishes. Ticket creation is off by default. Enabling it requires
the Jira project key and the issue type to file. Once the provider is saved,
its form loads from Jira the issue types the project offers and, for the chosen
issue type, the priorities a new issue of that type may be given; the issue
type and a priority for each finding severity are picked from those lists. A
severity given no priority, or an issue type whose create screen has no
priority field, leaves the ticket at the project's default priority.
Validating the provider checks that the project still offers the issue type
and the chosen priorities.

When a pipeline finishes, AIST files a ticket for each of its findings that is
active, not a duplicate, not dismissed, and not linked to any work item:

| Ticket field | Value |
|---|---|
| Summary | `[<product>] <finding title>` |
| Description | First line `AIST finding <id>`, then the link to the finding in AIST |
| Priority | The priority chosen for the finding's severity, otherwise the project's default |
| Labels | `aist`, and `sast` or `dast` |
| Assignee | none |

The summary carries the product name and the finding title to everyone who can
read the Jira project; the description carries only the link, so who can read
the rest of the finding is decided by AIST. Before filing, AIST searches the
configured project for the description line of each finding and files only the
findings that have no ticket there yet, so running the action again, or after
an interruption, does not duplicate tickets. A ticket moved to another project
is not found and the finding is filed again. Filings through one provider run
one at a time. When a search fails, the findings it covered are recorded as
failed and not filed.

The automatic run files a SAST finding only once it has an AI verdict; the
findings still without one are left unfiled and counted in the run's result.
Findings of a dynamic scan arrive triaged by the product that produced them and
are filed at once. The run is recorded as skipped when it leaves every eligible
finding for want of a verdict. An operator can run the action again from the
pipeline page; such a run files the eligible findings as they are (see
[pipeline actions](../product/pipeline-actions.md#run-an-action-again)).

A created ticket is linked to its finding as a work item only when the
provider is set to link created tickets; the link then takes its status from
the provider's recurring synchronization, which runs only when the provider has
sync enabled.

An operator can file the backlog of an organization with the
`file_finding_tickets <provider id>` management command, which applies the same
eligibility, verdict rule, contents and duplicate check to every finding of the
organization; `--dry-run` lists what it would file. Run it in the celeryworker
container, which can reach a tracker behind the provider's VPN.

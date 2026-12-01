# Pipeline actions

A pipeline action performs a configured delivery operation when a pipeline
reaches a selected status. Most actions belong to a saved launch configuration
so the same notification behavior can be reused across its runs. An
organization integration can also run an action when any pipeline of the
organization finishes: a Jira provider with ticket creation enabled files a
ticket for each eligible finding (see [Jira integration](../integrations/jira.md#create-tickets-for-findings)).

![Pipeline action trigger and execution](../assets/pipeline-actions.svg)

## Configure an action

An action selects:

- the pipeline status that triggers it;
- a handler such as Slack, email, or write-log;
- handler-specific, non-secret options such as channels, recipients, title, or
  summary format.

Credentials remain in the organization integration and are resolved when the
action runs. They are not copied into the launch configuration.

When AIST accepts a launch request, it copies the action definitions into that
request's non-secret snapshot. Editing or deleting the saved launch
configuration later affects future launches, not the already accepted run.

## What happens at the trigger

1. The pipeline reaches the configured status.
2. AIST selects the matching actions captured for that run, and, once the
   pipeline has finished, the actions of the organization's integrations.
3. Each action runs in a background worker and records its outcome on the
   pipeline.

AIST atomically claims one attempt for each action, pipeline, and trigger status.
Repeated status delivery does not deliberately invoke the handler again. The
record then changes from pending to started, and then to performed, failed, or
skipped. A skipped action had nothing it may do and says why; the ticket
action, for example, is skipped when none of the pipeline's eligible findings
has an AI verdict yet. A run whose worker is lost stays started.

This is at-most-once application behavior, not a guarantee from an external
provider. If the process loses contact after sending but before observing the
response, AIST does not automatically repeat a delivery whose external outcome
is uncertain. An abrupt process stop can leave the attempt pending until an
operator reconciles it.

## Run an action again

The pipeline page in the administration area lists the action runs of a
finished pipeline and offers to run each action again. A run requested there is
recorded as a new attempt under its own key, together with the operator who
requested it, and runs in a background worker like any other; the worker checks
again that the operator may still run it. While an attempt of the same action is still
pending or started, another one is refused; an attempt not updated for an hour
is taken as abandoned by a lost worker and no longer blocks a new one. An
integration action that was
enabled only after the pipeline finished can be run there for the first time.

An action reports a pipeline event. It does not change the source version,
finding disposition, risk acceptance, or work-item status; the ticket action
may link the tickets it creates to their findings when its provider is set to.

See [Slack integration](../integrations/slack.md) for Slack-specific setup.

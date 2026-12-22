# Pipeline execution

A pipeline is the durable history of one admitted execution or one report
import. It connects the selected project and source version to progress, logs,
imported tests and findings, and any later AI responses.

![Pipeline execution from launch to review](../assets/pipeline-execution.svg)

## Start with durable intent

A run can begin from a direct start, a saved launch configuration, a due
schedule, or a verified SCM event. Starting and stopping runs, and saving
launch configurations and schedules, are
[platform-administrator operations](../security/access-control-and-roles.md#platform-administrator-operations).
The SCM event is a pull request opened or updated in a repository imported
from GitHub; a pull request whose branch lives in a fork starts nothing. Each
of these paths first creates a launch request. The request records what should run while AIST confirms that its stored
authority, configuration, and execution target are still valid. A request freezes
only non-secret inputs: what a run needs from the organization's integrations,
including the credentialed source location and any
[build environment](../integrations/build-environment.md) variables, is resolved
when the run starts rather than kept with the request, so a rotated credential
reaches the next run without re-saving a launch configuration.

A pipeline does not exist merely because a request is queued. Admission creates
the pipeline only after readiness and capacity checks succeed. Until then, the
launch queue shows the request's current admission state without presenting it
as a running pipeline.

Admission acquires execution capacity and creates the pipeline in **Admitted**
with a durable publish intent. The worker's first accepted delivery moves it to
**Executing** and sets its start time. A repeated delivery cannot start a second
execution. **Finished** and **Finished with warnings** are terminal outcomes;
the finish time is recorded only on the first terminal transition.

## Execute the selected target

Each launch request selects one execution target:

- **SAST** prepares an isolated source workspace and runs the configured builder
  and analyzer containers;
- **DAST** invokes a standalone connector while the external DAST product owns
  the target-side scan and raw evidence.

Both targets use the same admission, capacity, pipeline lifecycle, generic
worker task, and result-import boundary. Cancellation follows the selected
driver: SAST stops locally, while DAST persists stop intent until the external
provider reaches a terminal state.

SAST has an effective source version at admission. A DAST binding whose target
requires a repository trigger records the selected Git branch or hash as its
trigger, then sets the effective version only after a validated provider
result maps the bound repository identity to an actual commit; a manual import
against that binding uses the same result-to-binding mapping. A DAST binding
whose target declares no repository requirement (a fixed-surface or
declared-stand scenario) carries no trigger, and its effective version is the
scan target itself: one durable version per target per project, reused by every
run of that target. Findings reach a project only through a version, so this is
what makes a perimeter result reachable when filtering findings by project.
An operator never creates such a version by hand — the import that produces the
findings owns it.

The administrative start page can build either a one-off SAST or DAST launch. A one-off
DAST launch selects an enabled binding and target-schema-valid parameters in
memory, plus an explicit Git source version when the binding's target requires
one. It does not create or alter a saved launch configuration.

## Import a result

Completed analyzers and standalone providers return a report through the
platform import boundary. AIST validates the report, associates imported tests
with the pipeline, and associates findings with the selected project version.

A SAST run imports each analyzer's report on its own. A report the platform
cannot import adds no findings, but the remaining reports are still imported;
the run records which analyzer's report failed and finishes with warnings. A
report that was never written is judged by the analyzer outcome the execution
runtime reports, not by the import.

A report produced outside AIST can also be imported manually. Confirmation
creates an import pipeline and skips analyzer execution, then joins the same
validation, import, and finding-processing lifecycle. The import workflow must
derive or validate the source version required by the selected format rather
than accepting an unrelated revision.

A SAST run applies the project profile's path and severity exclusions while its
reports are imported. A finding whose severity the profile excludes, or whose
path within the scanned source contains an excluded path pattern, is never
stored, so it does not reach deduplication, enrichment, or triage. Manually
imported reports and DAST results are imported without profile exclusions.

A report can also describe the run that produced it, rather than only its
findings. AIST keeps that description with the pipeline and presents it there, so
a run's own account of what it covered and what it spent stays attached to the
history it belongs to. The [DAST integration](../integrations/dast.md#reported-run-metadata)
describes what a dynamic result may report and how an unfamiliar or malformed
description is treated.

## Prepare findings for review

An empty valid result finishes without creating findings. Otherwise AIST waits
for import and deduplication to complete, enriches the findings with available
source context, identifies regressions, and advances the pipeline to human or
AI-assisted review. Deduplication of a pipeline's import always runs in the
background, whatever deduplication preference a user has set, because AIST
watches it to completion itself.

Import stores each finding's file path relative to the scanned source, so both
deduplication stages compare the same paths. Deduplication has two stages, and
the pipeline leaves deduplication only after both are done and their duplicates
are deleted. The first matches each finding against earlier findings of the
product by its imported identity. The second, for findings with a scanned
source tree, fingerprints the reported line of code of each remaining finding
and marks a finding whose line repeats an earlier finding of the same rule, in
the same file, as that finding's duplicate, so code that changed around the
finding does not bring it back as new; a finding whose file moved is not
matched. Enrichment, regression detection and triage therefore see only the
findings that survived both stages. When a stage does not finish in time, the
pipeline leaves deduplication with what has been decided so far.

Findings that describe a running system take the shorter tail: after
deduplication the pipeline finishes. Line fingerprints, source-context
enrichment that attaches source links, and code preparation for triage are all
about a source tree a dynamic result does not have, and AIST cannot
meaningfully triage a finding it has no code for. Such findings are imported,
deduplicated by their imported identity and reviewable by a human, but they
are not enriched and not sent for AI triage.

An execution or processing failure does not erase the pipeline. The terminal
outcome and available logs remain part of its history. Provider-controlled
messages are normalized before they are presented as a product outcome.

See [pipeline execution runtime](../architecture/sast-pipeline-runtime.md),
[DAST integration](../integrations/dast.md), [finding review](finding-review.md),
and [AI triage](ai-triage.md) for the responsibilities on either side of this
shared lifecycle.

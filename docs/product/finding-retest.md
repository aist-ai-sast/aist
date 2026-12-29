# Finding re-test

A re-test answers one question about findings AIST already holds: are they
fixed? It settles the existing records instead of asking a reviewer to compare
two scans. Only platform administrators can start one or list its answers. Its
comment, tags and status change are visible to everyone who can read the
finding, and so is the mark that a re-test is queued or running.

## Choose what to re-test

A platform administrator can start a re-test from three places:

- a finding in the portal, for that finding
- **Start bulk edit** on the portal's findings page, for the selected ones
- the page of the pipeline that found them, for some or all of its findings

One re-test takes findings of one DAST target, or those that code analyzers
found in one project on one version. They may come from different runs. Only
open findings can be chosen: one that is closed, a false positive, out of
scope, a duplicate, or risk accepted is not checked again. A finding that is
already being re-tested is refused until its answer arrives.

A window then shows where each finding will be checked. For DAST findings it
offers the target's environments and the addresses each declares; an address
can be changed for all findings of one service or for one finding. A note may
say what was fixed. A request through the API may also name the version that
carries the fix.

The re-test is a pipeline of its own and enters the same launch queue as any
other, with the same limits on what may run at once. When the organization's
DAST is busy, the window says that the re-test will wait.

The **Re-test** filter of the findings page lists the findings being re-tested
now, or those a re-test has answered about.

## How each kind of finding is checked

| Found by | What runs | What decides |
|---|---|---|
| DAST | One DAST run of the same target prepares the environment once, then checks the findings one by one | DAST's answer for each finding |
| A SAST analyzer | The project's pipeline with only the analyzers that found the chosen findings | Whether deduplication matched a result of this run to the finding |
| An agent analyzer | The same pipeline prepares the source, and the agent is asked about each finding; its search for new defects does not run | The agent's answer for each finding |

A DAST finding is checked on the instance it was found on unless the request
names another address, for example where the fix was deployed first. A finding
open on several instances is checked on each of them; one replacement address
is accepted for one named instance only. All addresses of a request must belong
to one environment. Otherwise DAST refuses the request, and each environment
needs its own re-test. Before launching, a preview shows where DAST would check each finding and what it would refuse.

An agent is asked about at most `AIST_LOCAL_TRIAGE_BATCH_SIZE` findings per
session. A session that fails leaves only its own findings unanswered.

The results of a SAST re-test are imported and deduplicated like any other. The
match is read from the finding history, which outlives the removed duplicate. A
defect that was not known before stays as a new finding.

The finding is fixed only when its analyzer succeeded and left no unexplained
report of the same rule in its file. If one is left, it may be the same defect
after its code was edited and moved. The answer is then "could not check", and
the comment names that place. It is also "could not check" when semgrep says it
could not fully analyse the file. Other analyzers do not say so.

## What an answer does

| Answer | Effect on the finding |
|---|---|
| Fixed | Closed as mitigated once every affected instance is fixed |
| Partly fixed, or fixed on some of the affected instances only | Stays open with the tag `aist:partially-fixed` |
| Not fixed | Stays open |
| Could not check | Stays as it was, tags included; the comment says what was missing |

Without a named environment DAST uses the target's default one, which may be
production. Any other environment must be named, and naming production is the
permission to test there. When a finding DAST knows to be on production is found
fixed elsewhere, it stays open with the tag `aist:fixed-not-on-production`. DAST
knows this only for a target that declares its production environment.

A re-test pipeline that ends without an answer, for example because it failed,
answers "could not check" for each finding it left open and names the reason.

If a reviewer settles a finding while its re-test runs, the reviewer's decision
stands and the answer is only recorded.

Every answer adds a comment to the finding. When nothing was checked, it gives
only the reason. Otherwise it states the result, the place and version checked,
and numbered steps: what to do, what a fixed and an unfixed
system show, and what the re-test saw. A reader can repeat the check from the
comment alone. For a SAST analyzer the steps name the file and rule but not how
the code was fixed, which an analyzer does not report.

## Related pages

- [Finding review](finding-review.md) for decisions made by a person
- [DAST integration](../integrations/dast.md) for the provider boundary
- [AI triage execution](../data-flows/ai-triage-execution.md) for agent sessions

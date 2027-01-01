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

A window then lists the chosen findings with where each was found. Everything
else in it is optional. By default DAST checks a finding as it was reported,
production included. The requester can name other addresses, for example where
the fix was deployed first, and write a note: what was fixed, or what to leave
out, such as production. Both reach the checking agent as context. Production is
checked beside the named addresses too, unless the note leaves it out. The
environment DAST prepares can be chosen too. A request through the API may also
name the version that carries the fix.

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

DAST is sent the id it exported the finding under and reads the finding from its
own records. A finding it has no record of is refused, and so is an address the
target excludes from testing. The window shows such a refusal before anything is
launched. Each finding is checked once and gets one answer, which lists the
addresses that were checked and what was seen at each.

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
| Fixed | Closed as mitigated, with every address it was seen at |
| Partly fixed | Stays open with the tag `aist:partially-fixed` |
| Not fixed | Stays open |
| Could not check | Stays as it was, tags included; the comment says what was missing |

A finding is about one part of the target. Its addresses say where the defect was
seen, not what has to be fixed one by one: a stand made anew has another address,
and some of them, such as a local address or a name made up for a probe, never
belonged to the target. DAST checks the part where it is served now, and a finding
of a test stand on production too, and gives one answer about the finding.

Whoever re-tests the finding decides whether it can be closed: for DAST, the
checking agent, from the report, the note and what it saw. AIST applies that
answer as it is. When the agent left out a place that matters, such as
production at the requester's wish, it answers "could not check" and names it.

A re-test pipeline that ends without an answer, for example because it failed,
answers "could not check" for each finding it left open and names the reason.

If a reviewer settles a finding while its re-test runs, the reviewer's decision
stands and the answer is only recorded.

Every answer adds a comment to the finding. When nothing was checked, it gives
the reason. Otherwise it states the result, the addresses and version checked, and
numbered steps: what to do, what a fixed and an unfixed system show, and what the
re-test saw. A reader can repeat the check from the
comment alone. For a SAST analyzer the steps name the file and rule but not how
the code was fixed, which an analyzer does not report.

## Related pages

- [Finding review](finding-review.md) for decisions made by a person
- [DAST integration](../integrations/dast.md) for the provider boundary
- [AI triage execution](../data-flows/ai-triage-execution.md) for agent sessions

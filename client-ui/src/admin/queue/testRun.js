export const measure = (id, label, value, selection = {}, extra = {}) => ({ id, label, value, selection, help: "", icon: "", ...extra });
const split = (accepted, discarded, running = 0) => ({ total: accepted + discarded + running, accepted, discarded, running });

/**
 * The `descriptor` and `page` the queue read API serves for a finished run: one job retried, one
 * completed first time, one the run never reached.
 */
export function finishedRun() {
  const retried = {
    item_id: "job-login", title: "Probe the login form", type: "job", status: "completed", phase: "2",
    attempt: 2, session_count: 2, actions: [],
    tokens: split(1_200_000, 300_000),
    sessions: [
      { session_id: "s-1", attempt: 1, outcome: "rejected", usage: { calls: 4 } },
      { session_id: "s-2", attempt: 2, outcome: "accepted", usage: { calls: 7 } },
    ],
    presentation: { facets: { spend: ["retried"] } },
  };
  const settled = {
    item_id: "job-headers", title: "Check security headers", type: "job", status: "completed", phase: "2",
    attempt: 1, session_count: 1, actions: [], tokens: split(400_000, 0),
    sessions: [{ session_id: "s-3", attempt: 1, outcome: "accepted", usage: { calls: 3 } }],
    presentation: { facets: {} },
  };
  const unreached = {
    item_id: "job-upload", title: "Try the upload endpoint", type: "job", status: "pending", phase: "2",
    attempt: 0, session_count: 0, actions: [], tokens: split(0, 0), sessions: [],
    presentation: { facets: { not_run: ["run_ended"] } },
  };
  const spend = {
    unit: "tokens", ...split(1_600_000, 300_000), retried_jobs: 1, unaccepted_jobs: 0,
    measures: [
      measure("total", "Tokens", 1_900_000),
      measure("discarded", "Discarded", 300_000),
      measure("retried", "Retried jobs", 1, { spend: "retried" }),
    ],
  };
  return {
    descriptor: {
      run_actions: [], action_catalog: {},
      vocabulary: {
        status: [measure("completed", "Completed"), measure("pending", "Pending")],
        phase: [measure("2", "Application checks")],
        kind: [measure("job", "Job")],
        contract: [],
        attempt_outcome: [
          measure("accepted", "Accepted", null, {}, { severity: "good" }),
          measure("rejected", "Rejected", null, {}, { severity: "bad" }),
        ],
      },
    },
    page: {
      revision: 9, total: 3, mutations_frozen: true,
      items: [retried, settled, unreached],
      presentation: {
        default_phase_id: "2", active_item_ids: [], control_item_ids: [], counts: [], groups: [], collections: [],
        spend,
        phases: [{
          id: "2", label: "Application checks", active: false, indicators: [], counts: [], results: [], groups: [],
          collections: [], total_label: "3 jobs · 0 technical",
          remaining: measure("open", "Remaining in phase", 0, { remaining: "open" }),
          not_run: measure("not_run", "Unfinished — run ended", 1, { not_run: "run_ended" }),
          spend,
        }],
      },
    },
  };
}

/** Simulated provider extension: values deliberately exceed the partial page. */
export function queuePresentationFixture() {
  const action = {
    name: "provider-command",
    method: "POST",
    href: "runs/test/queue/first/action",
    fields: [
      {
        name: "reason",
        type: "text",
        required: true,
        read_only: false,
        renderable: true,
        value: "",
        max_length: 200,
        help: "Explain the decision",
        values: [],
      },
    ],
  };
  const metric = {
    id: "provider-io",
    label: "Input / output",
    unit: "tokens",
    values: [
      { id: "provider-input", label: "Input", value: 1234 },
      { id: "provider-output", label: "Output", value: 4567 },
    ],
  };
  const row = (
    id: string,
    phase: string,
    status: string,
    collection: string,
  ) => ({
    item_id: id,
    title: `Job ${id}`,
    type: "provider-work",
    phase,
    status,
    queue_item: `Job ${id}`,
    objective: "Full investigation instructions",
    parent_job_id: id === "first" ? "parent" : "",
    agent_contract: "provider-check",
    actions: [structuredClone(action)],
    work_subjects: [],
    scope: [],
    inputs: [],
    plan_rows: [],
    required_outputs: [],
    dependent_jobs: [],
    attempt: 1,
    session_count: 1,
    presentation: {
      facets: {
        collection: [collection, "all"],
        status: [status],
        result: ["safe"],
      },
      results: [
        {
          id: "safe",
          label: "Safe",
          icon: "check",
          severity: "good",
          help: "Recorded outcome",
        },
      ],
    },
  });
  return {
    available: true,
    reading: false,
    stale: false,
    fetched_at: new Date().toISOString(),
    descriptor: {
      client_hints: { poll_interval_seconds: 1 },
      capabilities: ["queue:control"],
      execution: { claim_statuses: ["provider-running"] },
      vocabulary: {
        phase: [
          { id: "discovery-x", label: "Discovery" },
          { id: "checks-y", label: "Checks" },
        ],
        status: [
          { id: "provider-running", label: "Investigating", icon: "play" },
          { id: "provider-waiting", label: "Waiting", icon: "clock" },
        ],
        run_state: [{ id: "provider-running", label: "Running", icon: "play" }],
      },
      run_actions: [],
      enums: {},
      action_catalog: {
        "provider-command": {
          title: "Provider command",
          verb: "Apply provider command",
          icon: "pencil",
          effect: "Change this item",
        },
      },
    },
    page: {
      run_id: "test",
      revision: 7,
      run_state: "provider-running",
      state: "provider-running",
      mutations_frozen: false,
      total: 65,
      next_offset: 4,
      history: [],
      dropped_rows: 0,
      items: [
        row("first", "checks-y", "provider-running", "analysis"),
        row("technical", "checks-y", "provider-waiting", "technical"),
        row("parent", "discovery-x", "provider-waiting", "analysis"),
        row("control", "discovery-x", "provider-waiting", "control"),
      ],
      presentation: {
        version: 1,
        default_phase_id: "checks-y",
        default_collection_id: "all",
        active_item_ids: ["first"],
        control_item_ids: ["control"],
        collections: [
          {
            id: "all",
            label: "All items",
            value: 65,
            selection: { collection: "all" },
          },
        ],
        phases: [
          {
            id: "discovery-x",
            label: "Discovery",
            active: false,
            indicators: [{ id: "completed", icon: "check", value: 2 }],
          },
          {
            id: "checks-y",
            label: "Checks",
            active: true,
            total_label: "63 jobs total · 12 technical",
            default_collection_id: "analysis",
            indicators: [
              { id: "completed", icon: "check", value: 16 },
              { id: "remaining", icon: "clock", value: 47 },
            ],
            remaining: {
              id: "remaining",
              label: "Remaining in phase",
              value: 47,
              selection: { status: "provider-waiting" },
            },
            counts: [
              {
                id: "waiting",
                label: "Waiting",
                value: 47,
                icon: "clock",
                selection: { status: "provider-waiting" },
              },
            ],
            collections: [
              {
                id: "analysis",
                label: "Checks and analysis",
                value: 51,
                selection: { collection: "analysis" },
              },
              {
                id: "technical",
                label: "Technical",
                value: 12,
                selection: { collection: "technical" },
              },
            ],
            groups: [],
            results: [
              {
                id: "safe",
                label: "Safe",
                value: 10,
                selection: { result: "safe" },
              },
            ],
            metrics: [
              metric,
              {
                id: "provider-cache",
                label: "Cache",
                unit: "tokens",
                values: [
                  { id: "cache-new", label: "Cache write", value: 2000 },
                  { id: "cache-used", label: "Cache read", value: 9000 },
                ],
              },
            ],
            sample: {
              label: "Live · partial",
              help: "Observed from an active session",
            },
            metrics_help: "Thinking is included in output",
          },
        ],
      },
    },
  };
}

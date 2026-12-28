/** The author of what the person at the chat wrote; everything else is the agent's. */
export const OPERATOR = "operator";
export const ACTIVITY = { WORKING: "working", NEEDS_YOU: "needs_you" } as const;

/** One thing the agent said it was doing, and the commands it ran before the next one. */
export type Step = { at: number; text: string; actions: number; latest_action: string };
/** What a turn of the agent did; `completed_at` is null while it goes on. */
export type Report = { steps: Step[]; completed_at: number | null };
export type Message = {
  id: string;
  author: string;
  body: string;
  created_at: string;
  report?: Report;
  stopped?: boolean;
  /** The agent has not read it yet. */
  unread?: boolean;
};
/** Whose move it is, since when, and what is being done or asked. */
export type Activity = { state: typeof ACTIVITY[keyof typeof ACTIVITY]; since: string | null; detail: string };
export type Conversation = { messages: Message[]; activity: Activity | null };

type Provided = Omit<Message, "report"> & { progress?: { text: string; steps?: Step[]; completed_at: number | null } };

const text = (value: unknown) => typeof value === "string" ? value : "";

function reportOf({ created_at, progress }: Provided): Report | undefined {
  if (!progress) return undefined;
  const said = Array.isArray(progress.steps) ? progress.steps.filter((step) => step && text(step.text)) : [];
  const steps = said.length ? said.map((step) => ({ ...step, latest_action: text(step.latest_action) }))
    : text(progress.text) ? [{ at: Date.parse(created_at) / 1000, text: progress.text, actions: 0, latest_action: "" }] : [];
  return { steps, completed_at: progress.completed_at };
}

function activityOf(value: unknown): Activity | null {
  const { state, since, detail } = (value ?? {}) as Partial<Activity>;
  const known = Object.values(ACTIVITY).find((item) => item === state);
  return known ? { state: known, since: text(since) || null, detail: text(detail) } : null;
}

/**
 * The conversation in a provider's document, whichever agent job it is about. An old report may hold one text instead
 * of steps. A provider may send no `activity`: that the agent works then shows from its open report, or from `stoppable`.
 */
export function readConversation(messages: unknown, activity: unknown, stoppable: boolean): Conversation {
  const provided: Provided[] = Array.isArray(messages) ? messages.filter((message) => message && typeof message.body === "string") : [];
  const read = provided.map(({ progress, ...message }) => ({ ...message, report: reportOf({ ...message, progress }) }));
  if (activity !== undefined) return { messages: read, activity: activityOf(activity) };
  const open = read.find((message) => message.report?.completed_at === null);
  const last = open?.report?.steps[open.report.steps.length - 1];
  return {
    messages: read,
    activity: open || stoppable
      ? { state: ACTIVITY.WORKING, since: open?.created_at ?? null, detail: last?.latest_action || last?.text.trim().split("\n").pop() || "" } : null,
  };
}

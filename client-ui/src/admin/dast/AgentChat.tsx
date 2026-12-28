import { ClockCircleOutlined, PaperClipOutlined, SendOutlined } from "@ant-design/icons";
import { Bubble, Sender } from "@ant-design/x";
import { Badge, Button, Collapse, Spin, Typography } from "antd";
import { memo, useLayoutEffect, useMemo, useRef, useState, type ComponentProps, type ComponentRef } from "react";
import { ACTIVITY, OPERATOR, type Activity, type Conversation, type Message, type Report } from "../../lib/agentConversation";
import { counted } from "../../lib/counted";
import { formatDurationFromSeconds } from "../../lib/dateDisplay";
import { renderMarkdownMessage } from "../../lib/markdown";
import { Boundary } from "./Boundary";

type Entry = NonNullable<ComponentProps<typeof Bubble.List>["items"]>[number];
/** A sent message until the conversation has as many of the operator's messages as `place` counts. */
type Echo = { body: string; place: number };
/** The steps' row was opened or closed; `height` is what the list of steps takes up while open. */
type OnFold = (open: boolean, height: number) => void;

/** How near the end of the messages the reader still follows new ones, in pixels. */
const END_TOLERANCE = 40;

const heights = ({ scrollHeight, clientHeight }: HTMLElement) => `${scrollHeight}/${clientHeight}`;
const belowView = ({ scrollHeight, scrollTop, clientHeight }: HTMLElement) => scrollHeight - scrollTop - clientHeight;

function duration(milliseconds: number): string {
  return milliseconds < 60_000 ? "less than a minute" : formatDurationFromSeconds(Math.floor(milliseconds / 1000))!;
}

const Markdown = memo(function Markdown({ text, typed }: { text: string; typed?: boolean }) {
  return <div className="dast-markdown" dangerouslySetInnerHTML={{ __html: renderMarkdownMessage(text, { typed }) }} />;
});

/** A row with the number of steps, their duration and whether they were stopped, which unfolds to all of them. */
function Steps({ message, report: { steps, completed_at }, onFold }: { message: Message; report: Report; onFold: OnFold }) {
  const list = useRef<HTMLOListElement>(null);
  const label = completed_at === null ? `${counted(steps.length, "step")} so far`
    : [message.stopped && "Stopped", (steps.length > 0 || !message.stopped) && counted(steps.length, "step"),
      duration(completed_at * 1000 - Date.parse(message.created_at))].filter(Boolean).join(" · ");
  if (!steps.length) return <Typography.Text type="secondary">{label}</Typography.Text>;
  return (
    <Collapse ghost size="small" className="dast-steps" onChange={(open) => onFold(open.length > 0, list.current?.offsetHeight ?? 0)} items={[{
      key: "steps", label,
      children: <ol ref={list}>{steps.map((step, index) => (
        <li key={index}>
          <small>{[new Date(step.at * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }),
            step.actions && counted(step.actions, "action"), step.latest_action].filter(Boolean).join(" · ")}</small>
          {step.text}
        </li>
      ))}</ol>,
    }]} />
  );
}

/** The report's first step as text, and under it the row that lists every step, the first included. */
function reported(message: Message, report: Report, onFold: OnFold): Entry[] {
  const [first, ...later] = report.steps;
  const ended = report.completed_at !== null && (first || !message.body);
  return [
    ...(first ? [{ key: `${message.id}:first`, variant: "borderless" as const, content: <Markdown text={first.text} /> }] : []),
    ...(later.length || first?.actions || message.stopped || ended ? [{
      key: `${message.id}:steps`, variant: "borderless" as const, content: <Steps message={message} report={report} onFold={onFold} />,
    }] : []),
  ];
}

function waiting(key: string, body: string, caption: string): Entry {
  return {
    key, placement: "end", variant: "outlined", className: "dast-unread", content: <Markdown text={body} typed />,
    footer: <Typography.Text type="secondary"><ClockCircleOutlined /> {caption}</Typography.Text>,
  };
}

function entries({ messages, activity }: Conversation, echoes: Echo[], agent: string, onFold: OnFold): Entry[] {
  const inTurn = activity?.state === ACTIVITY.WORKING && activity.since !== null;
  return [
    ...messages.flatMap((message): Entry[] => {
      if (message.unread) return [waiting(message.id, message.body, inTurn ? `Waiting · ${agent} reads it after this step` : `Waiting for ${agent}`)];
      const own = message.author === OPERATOR;
      const said: Entry[] = message.body ? [{
        key: message.id, content: <Markdown text={message.body} typed={own} />,
        ...(own ? { placement: "end" } : { variant: message.stopped ? "outlined" : "borderless" }),
      }] : [];
      return [...(message.report ? reported(message, message.report, onFold) : []), ...said];
    }),
    ...echoes.map((echo) => waiting(`echo:${echo.place}`, echo.body, "Sending…")),
  ];
}

const MARK: Record<Activity["state"], JSX.Element> = {
  [ACTIVITY.WORKING]: <Spin size="small" />,
  [ACTIVITY.NEEDS_YOU]: <Badge status="error" />,
};

function ActivityLine({ activity, status, now, unread, button }: {
  activity: Activity | null; status: string; now: number; unread: number; button: JSX.Element | undefined;
}) {
  const facts = [activity?.since && duration(now - Date.parse(activity.since)), unread && `${unread} waiting`].filter(Boolean);
  return (
    <div className="dast-activity">
      {activity && MARK[activity.state]}
      <div>
        <strong role="status">{status}</strong>
        {facts.map((fact) => ` · ${fact}`)}
        {activity?.detail && <Typography.Text type="secondary" ellipsis={{ tooltip: true }}>{activity.detail}</Typography.Text>}
      </div>
      {button}
    </div>
  );
}

/**
 * A conversation with an agent job. `reply` and `stop` settle to whether the job's owner accepted them; a refusal is
 * told by the owner. Without `reply` nothing can be sent.
 */
export function AgentChat({ agent, conversation, status, now, enabled, placeholder, reply, stop, attach }: {
  /** The name the operator knows the agent by. */
  agent: string;
  conversation: Conversation;
  /** What the job is doing or needs, in words. Shown while there is an activity or a `stop`. */
  status: string;
  now: number;
  enabled: boolean;
  placeholder: string;
  reply?: (body: string) => Promise<boolean>;
  stop?: { label: string; press: () => Promise<boolean> };
  attach?: () => void;
}) {
  const list = useRef<ComponentRef<typeof Bubble.List>>(null);
  const field = useRef<ComponentRef<typeof Sender>>(null);
  const following = useRef(true);
  const seenHeights = useRef("");
  const [text, setText] = useState("");
  const [echoes, setEchoes] = useState<Echo[]>([]);
  const { messages, activity } = conversation;
  const own = messages.filter((message) => message.author === OPERATOR).length;
  const pending = useMemo(() => echoes.filter((echo) => echo.place > own), [echoes, own]);
  const items = useMemo(() => entries(conversation, pending, agent, (open, height) => {
    // Unfolded steps are there to be read, so what arrives next does not move them away.
    following.current = !open && belowView(list.current!.nativeElement) - height <= END_TOLERANCE;
  }), [conversation, pending, agent]);

  // A message also changes its height without an update: with the chat's width, or when its font arrives.
  useLayoutEffect(() => {
    const node = list.current?.nativeElement;
    if (!node) return undefined;
    const follow = () => {
      seenHeights.current = heights(node);
      if (following.current) node.scrollTo({ top: node.scrollHeight, behavior: "auto" });
    };
    follow();
    const sizes = new ResizeObserver(follow);
    [node, ...node.children].forEach((element) => sizes.observe(element));
    return () => sizes.disconnect();
  }, [items]);

  const submit = async (body: string) => {
    if (!reply || !enabled || !body.trim()) return;
    const echo = { body, place: own + pending.length + 1 };
    following.current = true;
    setEchoes([...pending, echo]);
    setText("");
    if (await reply(body)) return;
    setEchoes((current) => current.filter((item) => item !== echo));
    setText((current) => current.trim() ? `${body}\n\n${current}` : body);
  };
  const press = async () => {
    if (await stop?.press()) field.current?.focus();
  };

  return (
    <div className="dast-chat">
      <Boundary name="The messages" value={items}>
        <Bubble.List ref={list} className="dast-messages" items={items} autoScroll={false}
          onScroll={({ currentTarget }) => {
            // The browser scrolls too when the heights change; only the reader leaves the end.
            if (belowView(currentTarget) <= END_TOLERANCE) following.current = true;
            else if (heights(currentTarget) === seenHeights.current) following.current = false;
          }} />
      </Boundary>
      <Sender ref={field} className="dast-reply" value={text} onChange={setText} onSubmit={(body) => void submit(body)}
        placeholder={placeholder} autoSize={{ minRows: 2, maxRows: 8 }}
        header={(activity || stop) && <ActivityLine activity={activity} status={status} now={now}
          unread={messages.filter((message) => message.unread).length + pending.length}
          button={stop && <Button size="small" disabled={!enabled} onClick={() => void press()}>{stop.label}</Button>} />}
        prefix={attach && <Button type="text" aria-label="Attach a resource" title="Attach a resource" icon={<PaperClipOutlined />} onClick={attach} />}
        actions={(_, { components: { SendButton } }) => (
          <SendButton type="text" aria-label="Send message" title="Send message" icon={<SendOutlined />}
            disabled={!enabled || !reply || !text.trim()} />
        )} />
    </div>
  );
}

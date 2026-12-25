import { CommentOutlined, CompressOutlined, EyeInvisibleOutlined, ExpandOutlined, SettingOutlined } from "@ant-design/icons";
import { useQuery } from "@tanstack/react-query";
import { Alert, Button, Flex, Grid, Spin, Splitter, Tabs, Tag, Tooltip, Typography } from "antd";
import { memo, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { fetchJson } from "../../lib/api";
import {
  DELETE_ACTION, ONBOARDING_KIND, onboardingErrorText, placedOnboardingDocument, unsupportedOnboardingRequirements,
  type OnboardingAction, type OnboardingBlock, type OnboardingDocument, type OnboardingSummary, type OnboardingTask,
} from "../../lib/dastOnboarding";
import { Action } from "./ActionForm";
import { Attachment } from "./attachment";
import { Block, NoticeLine, TabLabel } from "./blocks";
import { Conversation, chatAction, chatButton } from "./chat";
import type { SendAction } from "./delivery";

export const REFRESH_INTERVAL_MS = 3_000;
const CHAT_SIZE = 400;

function Chat({ document, now, enabled, send, attach }: {
  document: OnboardingDocument;
  now: number;
  enabled: boolean;
  send: SendAction;
  attach: () => void;
}) {
  const host = useRef<HTMLDivElement>(null);
  const view = useRef<Conversation>();
  const latest = useRef({ document, enabled, send, attach });
  latest.current = { document, enabled, send, attach };
  useEffect(() => {
    const conversation = new Conversation(latest.current.document, latest.current.enabled,
      (action, values) => latest.current.send(action, values), () => latest.current.attach());
    view.current = conversation;
    host.current!.append(conversation.chat);
    return () => conversation.destroy();
  }, []);
  // `now` moves the elapsed time of a running investigation between two changes of the document.
  useEffect(() => view.current?.update(document, enabled), [document, enabled, now]);
  return <div ref={host} className="dast-chat-host" />;
}

const Proposal = memo(function Proposal({ document, settings, disabled, send, showChat }: {
  document: OnboardingDocument;
  settings: OnboardingAction[];
  disabled: boolean;
  send: SendAction;
  showChat?: () => void;
}) {
  const blocks = document.blocks.filter((block) => block.tab);
  const [chosen, setChosen] = useState("");
  const titles = [...new Set(blocks.map((block) => block.tab))] as string[];
  const form = (action: OnboardingAction) => (
    <Action key={action.id} action={action} digest={document.descriptor_digest} disabled={disabled} send={send} />
  );
  const tabs = titles.map((title) => {
    const own = blocks.filter((block) => block.tab === title);
    return {
      key: `tab:${title}`,
      label: <TabLabel title={title} blocks={own} />,
      children: <Flex vertical gap={20}>{own.map((block) => <Block key={block.id} block={block} value={document.data[block.data_key]} />)}</Flex>,
    };
  });
  tabs.push({
    key: "settings", label: <><SettingOutlined /> Settings</>, children: <>{settings.map(form)}</>,
  });
  // A tab the document no longer offers gives way to its first one.
  const shown = tabs.some((tab) => tab.key === chosen) ? chosen : tabs[0].key;
  return (
    <Tabs className="dast-tabs" items={tabs} activeKey={shown} onChange={setChosen}
      tabBarExtraContent={showChat && <Button type="text" icon={<CommentOutlined />} onClick={showChat}>Show chat</Button>} />
  );
});

function BindingResults({ task }: { task: OnboardingSummary }) {
  return (
    <div data-dast="binding-results" aria-live="polite">
      {Object.values(task.binding_results ?? {}).map((result) => (
        <NoticeLine
          key={`${result.target}:${result.revision}`}
          type={result.binding_id ? "success" : result.error_code ? "warning" : "info"}
          title={result.target}
          lines={[result.binding_id
            ? "Binding created for this project. Scan launch is a separate action."
            : onboardingErrorText(result.error_code) || "Waiting for catalog synchronization and binding."]}
        />
      ))}
    </div>
  );
}

function status(online: boolean, task: OnboardingSummary): string {
  if (!online) return "Connection interrupted · input retained";
  return onboardingErrorText(task.error_code) || (task.fetched_at ? "Connected to AIST" : "Waiting for DAST response");
}

/** Where each action belongs: sent from the chat, uploaded beside it, always in view, or among the settings. */
function placed(document: OnboardingDocument, unsupported: boolean) {
  const chat = unsupported ? [] : [chatAction(document)?.action.id, chatButton(document)?.id];
  const offered = document.actions.filter((action) => action.id !== DELETE_ACTION && !chat.includes(action.id));
  const prominent = offered.filter((action) => action.prominent);
  const attachments = offered.filter((action) => action.transport === "file" && !action.prominent);
  return { offered, prominent, attachments, settings: offered.filter((action) => !prominent.includes(action) && !attachments.includes(action)) };
}

/** One onboarding task. It stays mounted while hidden, so drafts, tabs and scroll positions survive a switch. */
export function TaskPanel({ task, url, now, active, listed, deleting, busy, send }: {
  task: OnboardingSummary;
  url: string;
  now: number;
  active: boolean;
  listed: boolean;
  deleting: boolean;
  busy: boolean;
  send: (taskId: string, document: OnboardingDocument, ...command: Parameters<SendAction>) => Promise<void>;
}) {
  const { id } = task;
  const version = task.document_version;
  // One query for the task, not one per version: a failed read then keeps the last document and the input typed over it.
  const { data, isError, refetch } = useQuery({
    queryKey: ["dast-onboarding-document", id],
    queryFn: async () => ({ version, document: (await fetchJson<OnboardingTask>(url)).document }),
    enabled: active,
    staleTime: Infinity,
    refetchInterval: (query) => query.state.status === "error" && REFRESH_INTERVAL_MS,
  });
  const outdated = data !== undefined && data.version !== version;
  useEffect(() => {
    if (active && outdated) void refetch();
  }, [active, outdated, version, refetch]);
  const wide = Grid.useBreakpoint().lg;
  const [attaching, setAttaching] = useState("");
  const [chosenView, setView] = useState<"both" | "chat" | "proposal">();
  const [chatSize, setChatSize] = useState(CHAT_SIZE);
  const showBoth = useCallback(() => setView("both"), []);
  const document = useMemo(() => data && "descriptor_digest" in data.document
    ? placedOnboardingDocument(data.document as OnboardingDocument) : undefined, [data]);
  const unsupported = useMemo(() => document ? unsupportedOnboardingRequirements(document) : [], [document]);
  const online = listed && !isError;
  const ready = online && !unsupported.length && !deleting && !busy;
  const current = useRef({ document, ready });
  current.current = { document, ready };
  const dispatch = useMemo<SendAction>(() => (...command) => {
    const { document, ready } = current.current;
    if (!document || !ready) return Promise.reject(new Error("Refresh the task before sending another command."));
    return send(id, document, ...command);
  }, [id, send]);

  const conversation = document?.blocks.some((block) => block.kind === ONBOARDING_KIND.CONVERSATION);
  const actions = useMemo(() => document && placed(document, unsupported.length > 0), [document, unsupported]);
  if (attaching && !actions?.attachments.some((action) => action.id === attaching)) setAttaching("");
  const untabbed = document?.blocks.filter((block) => !block.tab && block.kind !== ONBOARDING_KIND.CONVERSATION) ?? [];
  const isStages = (block: OnboardingBlock) => block.kind === ONBOARDING_KIND.STAGES;
  const stages = conversation ? untabbed.filter(isStages) : [];
  // Until there is something to review or decide, the conversation has the whole screen.
  const reviewable = document?.blocks.some((block) => block.tab) || Boolean(actions?.prominent.length);
  const view = chosenView ?? (reviewable ? "both" : "chat");
  const expandLabel = view !== "chat" ? "Expand the chat" : reviewable ? "Back to the proposal" : "Show settings";

  return (
    <div className="dast-task" hidden={!active}>
      <header className="dast-conversation-heading">
        <Flex gap={12} align="center" className="dast-title">
          <Typography.Title level={4} data-dast="title" ellipsis={{ tooltip: true }}>{task.title || "Loading the form from DAST…"}</Typography.Title>
          {/* The stages say it themselves. */}
          {!stages.length && (task.status || task.provider_state) && (
            <Tag bordered={false} data-dast="state">{task.status || task.provider_state}</Tag>
          )}
        </Flex>
        <div className="dast-stages">
          {document && stages.map((block) => (
            <Block key={block.id} block={block} value={document.data[block.data_key]} />
          ))}
        </div>
        <div className="dast-freshness" role="status">
          <span data-dast="connection">{status(online, task)}</span>
          <small>{task.fetched_at ? `Last DAST response: ${new Date(task.fetched_at).toLocaleString()}` : "No DAST response yet"}</small>
        </div>
      </header>
      <div className="dast-notices">
        <BindingResults task={task} />
        {conversation && document && untabbed.filter((block) => !isStages(block)).map((block) => (
          <Block key={block.id} block={block} value={document.data[block.data_key]} />
        ))}
      </div>
      {unsupported.length > 0 && (
        <Alert type="warning" showIcon message={`Update AIST to use this provider document: ${unsupported.join(", ")}`} />
      )}
      {!document && !isError && <Spin className="dast-empty" />}
      {document && actions && !conversation && (
        <div className="dast-document dast-intake">
          {document.description && <Typography.Paragraph>{document.description}</Typography.Paragraph>}
          {document.blocks.map((block) => <Block key={block.id} block={block} value={document.data[block.data_key]} />)}
          {actions.offered.map((action) => (
            <Action key={action.id} action={action} digest={document.descriptor_digest} disabled={!ready} send={dispatch} />
          ))}
        </div>
      )}
      {document && actions && conversation && (
        <Splitter layout={wide ? "horizontal" : "vertical"} className="dast-conversation"
          onResize={([, size]) => { setView("both"); setChatSize(size); }}>
          <Splitter.Panel min={view === "chat" ? 0 : "30%"} size={view === "chat" ? 0 : undefined}>
            <div className="dast-proposal">
              <Proposal document={document} settings={actions.settings} disabled={!ready} send={dispatch}
                showChat={view === "proposal" ? showBoth : undefined} />
              {actions.prominent.length > 0 && (
                <footer className="dast-decision">
                  {actions.prominent.map((action) => (
                    <Action key={action.id} action={action} digest={document.descriptor_digest} disabled={!ready} send={dispatch} />
                  ))}
                </footer>
              )}
            </div>
          </Splitter.Panel>
          <Splitter.Panel min={view === "proposal" ? 0 : "20%"} size={view === "both" ? chatSize : view === "proposal" ? 0 : undefined}>
            <div className="dast-chat-column">
              <Flex justify="space-between" align="center" className="dast-chat-heading">
                <Typography.Text strong>Chat with DAST</Typography.Text>
                <Flex gap={8} align="center">
                  {actions.attachments.map((action) => (
                    <Attachment key={action.id} action={action} digest={document.descriptor_digest} disabled={!ready}
                      send={dispatch} open={attaching === action.id}
                      onOpenChange={(open) => setAttaching(open ? action.id : "")} />
                  ))}
                  <Tooltip title={expandLabel}>
                    <Button aria-label={expandLabel}
                      icon={view === "chat" ? <CompressOutlined /> : <ExpandOutlined />}
                      onClick={() => setView(view === "chat" ? "both" : "chat")} />
                  </Tooltip>
                  {view === "both" && (
                    <Tooltip title="Hide the chat">
                      <Button aria-label="Hide the chat" icon={<EyeInvisibleOutlined />} onClick={() => setView("proposal")} />
                    </Tooltip>
                  )}
                </Flex>
              </Flex>
              <Chat document={document} now={now} enabled={ready} send={dispatch}
                attach={() => setAttaching(actions.attachments[0]?.id ?? "")} />
            </div>
          </Splitter.Panel>
        </Splitter>
      )}
    </div>
  );
}

import { CommentOutlined, CompressOutlined, EyeInvisibleOutlined, ExpandOutlined, SettingOutlined } from "@ant-design/icons";
import { Button, Flex, Grid, Splitter, Tabs, Tooltip, Typography } from "antd";
import { memo, useCallback, useMemo, useState } from "react";
import { DELETE_ACTION, type OnboardingAction, type OnboardingDocument } from "../../lib/dastOnboarding";
import { Action } from "./ActionForm";
import { Attachment } from "./attachment";
import { Block, TabLabel } from "./blocks";
import { Chat, chatAction, chatButton } from "./chat";
import type { SendAction } from "./delivery";

const CHAT_SIZE = 400;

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

/** Where each action belongs: sent from the chat, uploaded beside it, always in view, or among the settings. */
function placed(document: OnboardingDocument, unsupported: boolean) {
  const chat = unsupported ? [] : [chatAction(document)?.action.id, chatButton(document)?.id];
  const offered = document.actions.filter((action) => action.id !== DELETE_ACTION && !chat.includes(action.id));
  const prominent = offered.filter((action) => action.prominent);
  const attachments = offered.filter((action) => action.transport === "file" && !action.prominent);
  return { prominent, attachments, settings: offered.filter((action) => !prominent.includes(action) && !attachments.includes(action)) };
}

/** What a task's document offers to review and decide, beside its chat; the operator chooses how they share the screen. */
export function Workspace({ document, supported, ready, now, send }: {
  document: OnboardingDocument;
  supported: boolean;
  ready: boolean;
  now: number;
  send: SendAction;
}) {
  const wide = Grid.useBreakpoint().lg;
  const [attaching, setAttaching] = useState("");
  const [chosenView, setView] = useState<"both" | "chat" | "proposal">();
  const [chatSize, setChatSize] = useState(CHAT_SIZE);
  const showBoth = useCallback(() => setView("both"), []);
  const actions = useMemo(() => placed(document, !supported), [document, supported]);
  if (attaching && !actions.attachments.some((action) => action.id === attaching)) setAttaching("");
  // Until there is something to review or decide, the conversation has the whole screen.
  const reviewable = document.blocks.some((block) => block.tab) || actions.prominent.length > 0;
  const view = chosenView ?? (reviewable ? "both" : "chat");
  const expandLabel = view !== "chat" ? "Expand the chat" : reviewable ? "Back to the proposal" : "Show settings";

  return (
    <Splitter layout={wide ? "horizontal" : "vertical"} className="dast-conversation"
      onResize={([, size]) => { setView("both"); setChatSize(size); }}>
      <Splitter.Panel min={view === "chat" ? 0 : "30%"} size={view === "chat" ? 0 : undefined}>
        <div className="dast-proposal">
          <Proposal document={document} settings={actions.settings} disabled={!ready} send={send}
            showChat={view === "proposal" ? showBoth : undefined} />
          {actions.prominent.length > 0 && (
            <footer className="dast-decision">
              {actions.prominent.map((action) => (
                <Action key={action.id} action={action} digest={document.descriptor_digest} disabled={!ready} send={send} />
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
                  send={send} open={attaching === action.id}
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
          <Chat document={document} now={now} enabled={ready} send={send}
            attach={actions.attachments.length ? () => setAttaching(actions.attachments[0].id) : undefined} />
        </div>
      </Splitter.Panel>
    </Splitter>
  );
}

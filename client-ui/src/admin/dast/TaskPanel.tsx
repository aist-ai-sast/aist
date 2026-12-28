import { Alert, Flex, Spin, Tag, Typography } from "antd";
import {
  DELETE_ACTION, ONBOARDING_KIND, onboardingErrorText, type OnboardingBlock, type OnboardingDocument, type OnboardingSummary,
} from "../../lib/dastOnboarding";
import { Action } from "./ActionForm";
import { Block, NoticeLine } from "./blocks";
import type { SendAction } from "./delivery";
import { useTaskDocument } from "./taskDocument";
import { Workspace } from "./Workspace";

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
  const { document, unsupported, isError, ready, dispatch } = useTaskDocument({
    task, url, active, available: listed && !deleting && !busy, send,
  });
  const conversation = document?.blocks.some((block) => block.kind === ONBOARDING_KIND.CONVERSATION);
  const untabbed = document?.blocks.filter((block) => !block.tab && block.kind !== ONBOARDING_KIND.CONVERSATION) ?? [];
  const isStages = (block: OnboardingBlock) => block.kind === ONBOARDING_KIND.STAGES;
  const stages = conversation ? untabbed.filter(isStages) : [];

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
          <span data-dast="connection">{status(listed && !isError, task)}</span>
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
      {document && !conversation && (
        <div className="dast-document dast-intake">
          {document.description && <Typography.Paragraph>{document.description}</Typography.Paragraph>}
          {document.blocks.map((block) => <Block key={block.id} block={block} value={document.data[block.data_key]} />)}
          {document.actions.filter((action) => action.id !== DELETE_ACTION).map((action) => (
            <Action key={action.id} action={action} digest={document.descriptor_digest} disabled={!ready} send={dispatch} />
          ))}
        </div>
      )}
      {document && conversation && (
        <Workspace document={document} supported={!unsupported.length} ready={ready} now={now} send={dispatch} />
      )}
    </div>
  );
}

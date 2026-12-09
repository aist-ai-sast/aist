import React, { useState } from "react";
import {
  Alert,
  Button,
  Collapse,
  Descriptions,
  Drawer,
  Empty,
  Space,
  Tabs,
  Tag,
  Tooltip,
  Typography,
} from "antd";
import {
  ApartmentOutlined,
  BulbOutlined,
  CheckCircleOutlined,
  ClockCircleOutlined,
  CloseCircleOutlined,
  DatabaseOutlined,
  EditOutlined,
  EyeOutlined,
  FileTextOutlined,
  FolderOpenOutlined,
  ForwardOutlined,
  HistoryOutlined,
  InfoCircleOutlined,
  LockOutlined,
  PauseCircleOutlined,
  PlayCircleOutlined,
  StopOutlined,
  UploadOutlined,
} from "@ant-design/icons";
import { QueueAction } from "./QueueActions.jsx";
import { TokenBars, TokenFigures } from "./TokenBars.jsx";

const { Text, Paragraph } = Typography;
const iconMap = {
  play: PlayCircleOutlined,
  clock: ClockCircleOutlined,
  pause: PauseCircleOutlined,
  bulb: BulbOutlined,
  hourglass: ClockCircleOutlined,
  upload: UploadOutlined,
  alert: InfoCircleOutlined,
  ban: StopOutlined,
  forward: ForwardOutlined,
  check: CheckCircleOutlined,
  x: CloseCircleOutlined,
  pencil: EditOutlined,
  note: FileTextOutlined,
};
export const Icon = ({ name, ...props }) =>
  React.createElement(iconMap[name] || InfoCircleOutlined, {
    "aria-hidden": true,
    ...props,
  });
export const term = (run, kind, id) =>
  run.descriptor.vocabulary[kind]?.find((t) => t.id === id) || {
    id,
    label: id,
    icon: "",
    severity: "",
  };
export const shade = (t) =>
  `var(--color-${{ bad: "panel-red", attention: "panel-yellow", good: "panel-green", info: "dd-interactive-700" }[t.severity] || "text-faint"})`;
export const title = (row) => row.title || row.item_id;
const present = (v) =>
  v !== null &&
  v !== undefined &&
  v !== "" &&
  (!Array.isArray(v) || v.length > 0);
const label = (k) =>
  k.replaceAll("_", " ").replace(/^./, (s) => s.toUpperCase());
/** A worded term — label, help, icon, severity — as a tinted tag; `attributes` go on the tag. */
export function TermTag({ term: t, ...attributes }) {
  return (
    <Tooltip title={t.help}>
      <Tag
        bordered={false}
        icon={<Icon name={t.icon} />}
        style={{
          color: shade(t),
          background: `color-mix(in srgb, ${shade(t)} 7%, transparent)`,
        }}
        {...attributes}
      >
        {t.label}
      </Tag>
    </Tooltip>
  );
}

/** One id from the run's vocabulary — a status, an attempt outcome — as the descriptor words and marks it. */
export const Term = ({ run, kind, id }) => <TermTag term={term(run, kind, id)} />;
export const Status = ({ run, row }) => (
  <Term run={run} kind="status" id={row.status} />
);
function Fields({ value }) {
  return (
    <Descriptions
      size="small"
      column={1}
      bordered
      items={Object.entries(value)
        .filter(([, v]) => present(v))
        .map(([key, v]) => ({
          key,
          label: label(key),
          children:
            typeof v === "object" ? (
              <pre>{JSON.stringify(v, null, 2)}</pre>
            ) : (
              String(v)
            ),
        }))}
    />
  );
}
function ActionButton(props) {
  return <QueueAction {...props} Icon={Icon} />;
}

/** One attempt's usage laid out as its phase's token metrics, so every token chart on the page reads alike. */
function sessionMetrics(metrics, usage) {
  return (metrics || []).map((metric) => ({
    ...metric,
    values: metric.values.map((entry) => ({
      ...entry,
      value: usage?.[entry.id] ?? null,
    })),
  }));
}

/** A job's attempts, one per DAST session, each with how it ended and what it spent. */
function SessionAttempts({ run, row }) {
  const [open, setOpen] = useState(null);
  if (!row.sessions?.length) return null;
  const metrics = run.page.presentation?.phases?.find(
    (phase) => phase.id === row.phase,
  )?.metrics;
  return (
    <section className="wb-attempts" aria-label="Attempts">
      <h3>Attempts</h3>
      {row.sessions.map((session) => {
        const key = `${session.session_id}:${session.agent_id || ""}`;
        const expanded = open === key;
        return (
          <div className="wb-attempt" key={key} data-attempt={session.attempt}>
            <Button
              type="text"
              block
              className="wb-attempt-row"
              aria-expanded={expanded}
              disabled={!metrics?.length}
              onClick={() => setOpen(expanded ? null : key)}
            >
              <Space>
                <b>Attempt {session.attempt}</b>
                {session.usage?.calls != null && (
                  <span className="muted">{session.usage.calls} calls</span>
                )}
                {session.agent_id && (
                  <span className="muted">{session.agent_type || "agent"}</span>
                )}
                {session.outcome && (
                  <Term run={run} kind="attempt_outcome" id={session.outcome} />
                )}
              </Space>
            </Button>
            {expanded && (
              <div className="wb-token-pair">
                {sessionMetrics(metrics, session.usage).map((metric) => (
                  <section key={metric.id}>
                    <TokenBars group={metric} />
                  </section>
                ))}
              </div>
            )}
          </div>
        );
      })}
    </section>
  );
}

export function ItemDrawer({
  run,
  row,
  onClose,
  onCommand,
  onNavigate,
  onBack,
  stale,
}) {
  if (!row) return null;
  const history =
    row.history ||
    (run.page.history || []).filter((x) => x.item_id === row.item_id);
  const facts = Object.fromEntries(
    Object.entries(row).filter(
      ([key]) => !["actions", "work_subjects", "objective"].includes(key),
    ),
  );
  return (
    <Drawer
      open
      rootClassName="aist-queue-overlay"
      onClose={onClose}
      width={740}
      title={
        <Space>
          <FolderOpenOutlined aria-hidden="true" />
          Queue item
        </Space>
      }
      extra={<Tag>{term(run, "kind", row.type).label}</Tag>}
      footer={
        <div className="drawer-footer">
          <Space wrap>
            {(row.actions || []).map((action) => (
              <ActionButton
                key={action.name}
                run={run}
                action={action}
                onClick={(action) => onCommand(action, row.item_id)}
              />
            ))}
          </Space>
          {!row.actions?.length && (
            <Text type="secondary">
              <LockOutlined aria-hidden="true" /> DAST does not allow changes to
              this item.
            </Text>
          )}
          <Button onClick={onClose}>Close</Button>
        </div>
      }
    >
      {stale && (
        <Alert
          showIcon
          type="warning"
          message="This item is missing from the latest snapshot. Previously received details are shown; commands are unavailable."
        />
      )}
      <Space wrap>
        <Status run={run} row={row} />
        {row.phase && (
          <Tag>
            Phase {row.phase} · {term(run, "phase", row.phase).label}
          </Tag>
        )}
      </Space>
      {onBack && <Button onClick={onBack}>Back to child job</Button>}
      {row.parent_job_id && (
        <div className="parent-navigation">
          <Text type="secondary">Parent job · </Text>
          {onNavigate &&
          run.page.items.some((p) => p.item_id === row.parent_job_id) ? (
            <Button
              type="link"
              onClick={() =>
                onNavigate(
                  run.page.items.find((p) => p.item_id === row.parent_job_id),
                )
              }
            >
              {row.parent_job_id}
            </Button>
          ) : (
            <span>
              {row.parent_job_id}
              {onNavigate ? " · not in this snapshot" : ""}
            </span>
          )}
        </div>
      )}
      <h2 className="item-heading">{title(row)}</h2>
      <Paragraph copyable className="muted item-id">
        {row.item_id}
      </Paragraph>
      <Tabs
        items={[
          {
            key: "overview",
            label: (
              <Space>
                <EyeOutlined aria-hidden="true" />
                Overview
              </Space>
            ),
            children: (
              <>
                <div className="fact-strip">
                  <span>
                    Attempt <b>{row.attempt}</b>
                  </span>
                  <span>
                    Sessions <b>{row.session_count}</b>
                  </span>
                  {row.tokens?.total != null && (
                    <span>
                      Tokens <TokenFigures tokens={row.tokens} />
                    </span>
                  )}
                  <span>
                    {term(run, "contract", row.agent_contract).label ||
                      row.executor}
                  </span>
                </div>
                <SessionAttempts run={run} row={row} />
                {row.wait_reason && (
                  <Alert
                    showIcon
                    message={term(run, "wait", row.wait_reason).label}
                    description={term(run, "wait", row.wait_reason).help}
                  />
                )}
                <h3>Results</h3>
                {row.work_subjects?.length ? (
                  row.work_subjects.map((subject, i) => (
                    <section className="result" key={i}>
                      <Space wrap>
                        <Tag
                          icon={
                            <Icon
                              name={
                                term(run, "verdict_status", subject.status).icon
                              }
                            />
                          }
                        >
                          {term(run, "verdict_status", subject.status).label ||
                            "No verdict"}
                        </Tag>
                        <Text type="secondary">
                          {term(run, "subject_role", subject.role).label}
                        </Text>
                      </Space>
                      <h4>{subject.item}</h4>
                      <Paragraph>
                        {subject.conclusion ||
                          "No conclusion has been provided yet."}
                      </Paragraph>
                      <Fields
                        value={Object.fromEntries(
                          Object.entries(subject).filter(
                            ([k]) =>
                              ![
                                "item",
                                "conclusion",
                                "status",
                                "role",
                              ].includes(k),
                          ),
                        )}
                      />
                    </section>
                  ))
                ) : (
                  <Empty
                    image={Empty.PRESENTED_IMAGE_SIMPLE}
                    description="No result provided"
                  />
                )}
                <h3>DAST objective</h3>
                <Paragraph className="objective">
                  {row.objective || "No description provided"}
                </Paragraph>
                {row.operator_note && (
                  <Alert
                    showIcon
                    message="Operator note"
                    description={row.operator_note}
                  />
                )}
                <Collapse
                  items={[
                    {
                      key: "links",
                      label: (
                        <Space>
                          <ApartmentOutlined aria-hidden="true" />
                          Inputs and dependencies
                        </Space>
                      ),
                      children: (
                        <Fields
                          value={{
                            scope: row.scope,
                            inputs: row.inputs,
                            plan_rows: row.plan_rows,
                            required_outputs: row.required_outputs,
                            concurrency_key: row.concurrency_key,
                            parent_job_id: row.parent_job_id,
                            dependent_jobs: row.dependent_jobs,
                          }}
                        />
                      ),
                    },
                  ]}
                />
              </>
            ),
          },
          {
            key: "fields",
            label: (
              <Space>
                <DatabaseOutlined aria-hidden="true" />
                All fields
              </Space>
            ),
            children: <Fields value={facts} />,
          },
          {
            key: "history",
            label: (
              <Space>
                <HistoryOutlined aria-hidden="true" />
                History · {history.length}
              </Space>
            ),
            children: history.length ? (
              <>
                {row.history_total > history.length && (
                  <Paragraph type="secondary">
                    Latest {history.length} of {row.history_total} commands
                  </Paragraph>
                )}
                {history.map((item, i) => (
                  <Fields key={i} value={item} />
                ))}
              </>
            ) : (
              <Empty
                image={Empty.PRESENTED_IMAGE_SIMPLE}
                description="DAST has not provided command history for this item"
              />
            ),
          },
        ]}
      />
    </Drawer>
  );
}

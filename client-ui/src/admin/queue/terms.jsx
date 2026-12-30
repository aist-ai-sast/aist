import React from "react";
import { Tag, Tooltip } from "antd";
import {
  BlockOutlined,
  BulbOutlined,
  CheckCircleOutlined,
  ClearOutlined,
  ClockCircleOutlined,
  CloseCircleOutlined,
  DatabaseOutlined,
  EditOutlined,
  ExclamationCircleOutlined,
  FileTextOutlined,
  FlagOutlined,
  ForwardOutlined,
  GlobalOutlined,
  InfoCircleOutlined,
  PauseCircleOutlined,
  PlayCircleOutlined,
  ReloadOutlined,
  SafetyCertificateOutlined,
  SearchOutlined,
  StopOutlined,
  UnorderedListOutlined,
  UploadOutlined,
} from "@ant-design/icons";

/** The icon names a DAST descriptor uses. */
const ICONS = {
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
  exclamation: ExclamationCircleOutlined,
  pencil: EditOutlined,
  note: FileTextOutlined,
  refresh: ReloadOutlined,
  search: SearchOutlined,
  flag: FlagOutlined,
  layers: BlockOutlined,
  server: DatabaseOutlined,
  list: UnorderedListOutlined,
  shield: SafetyCertificateOutlined,
  globe: GlobalOutlined,
  broom: ClearOutlined,
};

/** The severities a DAST descriptor uses. */
const SEVERITY_COLORS = {
  bad: "panel-red",
  attention: "panel-yellow",
  good: "panel-green",
  info: "dd-interactive-700",
};

/** The antd alert a severity is shown as. */
const ALERT_TYPES = {
  bad: "error",
  attention: "warning",
  good: "success",
  info: "info",
};

export const alertType = (t) => ALERT_TYPES[t.severity] || "info";

export const Icon = ({ name, ...props }) =>
  React.createElement((Object.hasOwn(ICONS, name) && ICONS[name]) || InfoCircleOutlined, {
    "aria-hidden": true,
    ...props,
  });

/** The kinds of a DAST descriptor's vocabulary this page looks words up in. */
export const KIND = {
  attemptOutcome: "attempt_outcome",
  contract: "contract",
  kind: "kind",
  phase: "phase",
  runState: "run_state",
  status: "status",
  wait: "wait",
};

export const term = (run, kind, id) =>
  run.descriptor.vocabulary[kind]?.find((t) => t.id === id) || {
    id,
    label: id,
    icon: "",
    severity: "",
  };

export const shade = (t) =>
  `var(--color-${SEVERITY_COLORS[t.severity] || "text-faint"})`;

export const title = (row) => row.title || row.item_id;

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
  <Term run={run} kind={KIND.status} id={row.status} />
);

import React from "react";
import {
  Alert,
  Button,
  Drawer,
  Empty,
  Space,
  Tabs,
  Tag,
  Typography,
} from "antd";
import {
  DatabaseOutlined,
  EyeOutlined,
  FolderOpenOutlined,
  HistoryOutlined,
  LockOutlined,
} from "@ant-design/icons";
import { Fields } from "./Fields.jsx";
import { ItemOverview } from "./ItemOverview.jsx";
import { QueueAction } from "./QueueActions.jsx";
import { RowLink } from "./RowLink.jsx";
import { KIND, Status, term, title } from "./terms.jsx";

const { Text, Paragraph } = Typography;

function DrawerFooter({ run, row, onCommand, onClose }) {
  return (
    <div className="drawer-footer">
      <Space wrap>
        {(row.actions || []).map((action) => (
          <QueueAction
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
  );
}

function ItemHistory({ history, total }) {
  if (!history.length)
    return (
      <Empty
        image={Empty.PRESENTED_IMAGE_SIMPLE}
        description="DAST has not provided command history for this item"
      />
    );
  return (
    <>
      {total > history.length && (
        <Paragraph type="secondary">
          Latest {history.length} of {total} commands
        </Paragraph>
      )}
      {history.map((item, i) => (
        <Fields key={i} value={item} />
      ))}
    </>
  );
}

const tab = (key, TabIcon, text, children) => ({
  key,
  label: (
    <Space>
      <TabIcon aria-hidden="true" />
      {text}
    </Space>
  ),
  children,
});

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
  const historyTotal = row.history_total ?? history.length;
  const { actions, work_subjects, objective, ...facts } = row;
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
      extra={<Tag>{term(run, KIND.kind, row.type).label}</Tag>}
      footer={
        <DrawerFooter
          run={run}
          row={row}
          onCommand={onCommand}
          onClose={onClose}
        />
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
            Phase {row.phase} · {term(run, KIND.phase, row.phase).label}
          </Tag>
        )}
      </Space>
      {onBack && <Button onClick={onBack}>Back</Button>}
      {row.parent_job_id && (
        <div className="parent-navigation">
          <Text type="secondary">Parent job · </Text>
          <RowLink
            run={run}
            itemId={row.parent_job_id}
            label={row.parent_job_id}
            onNavigate={onNavigate}
          />
        </div>
      )}
      <h2 className="item-heading">{title(row)}</h2>
      <Paragraph copyable className="muted item-id">
        {row.item_id}
      </Paragraph>
      <Tabs
        items={[
          tab(
            "overview",
            EyeOutlined,
            "Overview",
            <ItemOverview run={run} row={row} onNavigate={onNavigate} />,
          ),
          tab(
            "fields",
            DatabaseOutlined,
            "All fields",
            <Fields value={facts} />,
          ),
          tab(
            "history",
            HistoryOutlined,
            `History · ${historyTotal}`,
            <ItemHistory history={history} total={historyTotal} />,
          ),
        ]}
      />
    </Drawer>
  );
}

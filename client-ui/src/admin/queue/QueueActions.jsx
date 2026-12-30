import React, { createContext, useContext } from "react";
import PermissionGate from "../../components/PermissionGate";
import { Button, Tooltip } from "antd";
import { EyeOutlined } from "@ant-design/icons";
import { Icon } from "./terms.jsx";

export const QueuePermission = createContext(false);

export function QueueAction({ run, action, onClick, iconOnly = false }) {
  const meta = run.descriptor.action_catalog[action.name] || {};
  const title = meta.title || meta.verb || action.name;
  const allowed = useContext(QueuePermission);
  return (
    <PermissionGate action="project_operate" decision={allowed}>
      <Tooltip title={meta.verb || title}>
        <Button
          className={
            "wb-action " + (iconOnly ? "wb-icon-action" : "wb-text-action")
          }
          size="small"
          type="text"
          danger={meta.danger}
          aria-label={title}
          icon={<Icon name={meta.icon} />}
          onClick={() => onClick(action)}
        >
          {iconOnly ? null : title}
        </Button>
      </Tooltip>
    </PermissionGate>
  );
}

/** The actions a list offers on a row; DAST keeps the others to the row's card. */
export const listedActions = (run, row) =>
  (row.actions || []).filter(
    ({ name }) => run.descriptor.action_catalog[name]?.in_list !== false,
  );

export function QueueItemActions({ run, row, onOpen, onCommand }) {
  return (
    <div className="wb-item-actions">
      <Tooltip title="Full details">
        <Button
          className="wb-action wb-icon-action"
          type="text"
          size="small"
          aria-label={"Details for " + row.item_id}
          icon={<EyeOutlined />}
          onClick={() => onOpen(row)}
        />
      </Tooltip>
      {listedActions(run, row).map((action) => (
        <QueueAction
          key={action.name}
          run={run}
          action={action}
          onClick={(action) => onCommand(action, row.item_id)}
          iconOnly
        />
      ))}
    </div>
  );
}

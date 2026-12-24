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
      {row.actions.map((action) => (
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

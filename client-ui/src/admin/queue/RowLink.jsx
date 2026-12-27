import React from "react";
import { Button } from "antd";

/** Another row of the queue, by its given label or else its id; opens that row when the snapshot holds it. */
export function RowLink({ run, itemId, label, onNavigate }) {
  const text = label || itemId;
  const row = run.page.items.find((item) => item.item_id === itemId);
  return row ? (
    <Button className="row-link" type="link" onClick={() => onNavigate(row)}>
      {text}
    </Button>
  ) : (
    <span>{text} · not in this snapshot</span>
  );
}

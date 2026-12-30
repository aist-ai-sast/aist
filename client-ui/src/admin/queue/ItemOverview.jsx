import React from "react";
import { Alert } from "antd";
import { CardSections } from "./CardSections.jsx";
import { KIND, term } from "./terms.jsx";

function WaitReason({ run, row }) {
  if (!row.wait_reason) return null;
  const reason = term(run, KIND.wait, row.wait_reason);
  return <Alert showIcon message={reason.label} description={reason.help} />;
}

function OperatorNote({ row }) {
  if (!row.operator_note) return null;
  return (
    <Alert showIcon message="Operator note" description={row.operator_note} />
  );
}

/** What a row is, how it went and what it found: the drawer's first tab, as DAST lays it out. */
export function ItemOverview({ run, row, onNavigate }) {
  return (
    <>
      <WaitReason run={run} row={row} />
      <OperatorNote row={row} />
      <CardSections
        key={row.item_id}
        run={run}
        row={row}
        onNavigate={onNavigate}
      />
    </>
  );
}

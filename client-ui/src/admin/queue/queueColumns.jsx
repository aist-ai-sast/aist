import React from "react";
import { Button, Tooltip } from "antd";
import { QueueItemActions } from "./QueueActions.jsx";
import { KIND, Status, TermTag, term, title } from "./terms.jsx";
import { TokenSplitCell } from "./QueueSpend.jsx";
import { value } from "./QueuePanels.jsx";

/**
 * The queue table's columns. A column with a `sortKey` is one the server orders the rows by; the
 * Phase column appears only while every phase is listed.
 */
export function queueColumns({ run, allPhases, onOpen, onCommand }) {
  const items = run.page.items;
  const parentOf = (row) =>
    items.find((parent) => parent.item_id === row.parent_job_id);
  return [
    {
      title: "Job and result",
      key: "work",
      sortKey: "job",
      render: (_, row) => (
        <div className="wb-job">
          <Button type="link" onClick={() => onOpen(row)}>
            {title(row)}
          </Button>
          <div className="wb-job-meta">
            <span>
              {term(run, KIND.contract, row.agent_contract).label ||
                row.executor ||
                term(run, KIND.kind, row.type).label}
            </span>
            {row.parent_job_id && (
              <Tooltip title={row.parent_job_id}>
                <Button
                  type="link"
                  size="small"
                  disabled={!parentOf(row)}
                  onClick={() => onOpen(parentOf(row))}
                >
                  Parent ↗
                </Button>
              </Tooltip>
            )}
            {(row.presentation?.results || []).map((verdict, index) => (
              <TermTag key={index} term={verdict} data-verdict={verdict.id} />
            ))}
          </div>
        </div>
      ),
    },
    {
      title: "Status",
      key: "state",
      sortKey: "status",
      width: 185,
      render: (_, row) => (
        <>
          <Status run={run} row={row} />
          {row.wait_reason && (
            <small className="wb-wait">
              {term(run, KIND.wait, row.wait_reason).label}
            </small>
          )}
        </>
      ),
    },
    ...(allPhases
      ? [{ title: "Phase", dataIndex: "phase", sortKey: "phase", width: 130, render: (phase) => term(run, KIND.phase, phase).label }]
      : []),
    {
      title: "Attempt",
      dataIndex: "attempt",
      sortKey: "attempt",
      width: 96,
      align: "center",
      render: value,
    },
    {
      title: "Tokens",
      key: "tokens",
      sortKey: "tokens",
      width: 150,
      render: (_, row) => <TokenSplitCell tokens={row.tokens} />,
    },
    {
      title: "Actions",
      key: "controls",
      width: 150,
      render: (_, row) => (
        <QueueItemActions
          run={run}
          row={row}
          onOpen={onOpen}
          onCommand={onCommand}
        />
      ),
    },
  ];
}

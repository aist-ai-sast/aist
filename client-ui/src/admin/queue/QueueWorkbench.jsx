import React, { useState } from "react";
import { Alert, Button, Empty, Space } from "antd";
import { QueueAction, listedActions } from "./QueueActions.jsx";
import { ItemDrawer } from "./ItemDrawer.jsx";
import { Icon, Status } from "./terms.jsx";
import {
  PhaseProgress,
  PhaseSequence,
  QueueFilters,
  RunningJobs,
  TokenPanel,
} from "./QueuePanels.jsx";
import { queueColumns } from "./queueColumns.jsx";
import { useQueueSelection } from "./useQueueSelection.js";
import { SortableTable } from "../shared/SortableTable.jsx";
import "./workbench.css";

/**
 * A DAST run's work queue: its phases, the jobs running now, and the table of its rows in the
 * order the server returns, narrowed by the chosen filters, with one row's details open.
 * `ordering` names the order the rows are in; `reordering` says another one is on its way.
 */
export default function QueueWorkbench({
  run,
  onCommand,
  header,
  ordering,
  reordering = false,
  onOrderingChange,
}) {
  const presentation = run.page.presentation;
  const items = run.page.items;
  const selection = useQueueSelection(run);
  const { phase, rows, page, setPage } = selection;
  const [selected, setSelected] = useState(null),
    [trail, setTrail] = useState([]);
  const currentSelection =
    selected && items.find((item) => item.item_id === selected.item_id);
  const claimed = items.filter((row) =>
    presentation
      ? presentation.active_item_ids?.includes(row.item_id)
      : run.descriptor.execution?.claim_statuses?.includes(row.status),
  );
  const controls = items.filter((row) =>
    presentation?.control_item_ids?.includes(row.item_id),
  );
  const inspect = (row) => {
    setTrail([]);
    setSelected(row);
  };
  const navigate = (row) => {
    setTrail((previous) => [...previous, selected]);
    setSelected(row);
  };
  const columns = queueColumns({
    run,
    allPhases: !phase,
    onOpen: inspect,
    onCommand,
  });
  return (
    <div className="wb">
      {header}
      {!presentation && (
        <Alert
          type="info"
          showIcon
          message="DAST has not provided phase progress or token usage for this snapshot."
        />
      )}
      <PhaseSequence run={run} selection={selection} />
      <RunningJobs
        run={run}
        rows={claimed}
        onOpen={inspect}
        onCommand={onCommand}
      />
      {(run.page.next_offset != null ||
        run.page.dropped_rows > 0 ||
        items.length < run.page.total) && (
        <Alert
          showIcon
          type="warning"
          message={`Partial list: ${items.length} of ${run.page.total}. The summary covers the scope reported by DAST.`}
        />
      )}
      <section className="surface wb-work">
        <div className="wb-work-heading">
          <div>
            <h2>
              {phase ? <><Icon name={phase.icon} /> {phase.label}</> : "All phases"}
            </h2>
          </div>
          <Space wrap>
            {(run.descriptor.run_actions || []).map((action) => (
              <QueueAction
                key={action.name}
                run={run}
                action={action}
                onClick={(action) => onCommand(action, "")}
              />
            ))}
            {controls.map((row) => (
              <React.Fragment key={row.item_id}>
                <Button onClick={() => inspect(row)}>
                  <Status run={run} row={row} />
                </Button>
                {listedActions(run, row).map((action) => (
                  <QueueAction
                    key={row.item_id + action.name}
                    run={run}
                    action={action}
                    onClick={(action) => onCommand(action, row.item_id)}
                  />
                ))}
              </React.Fragment>
            ))}
          </Space>
        </div>
        <PhaseProgress selection={selection} />
        <TokenPanel selection={selection} />
        <QueueFilters selection={selection} />
        <SortableTable
          rowKey="item_id"
          onRow={(row) => ({ "data-job-id": row.item_id })}
          dataSource={rows}
          columns={columns}
          ordering={ordering}
          loading={{ spinning: reordering, delay: 300 }}
          onOrderingChange={(next) => {
            setPage(1);
            onOrderingChange?.(next);
          }}
          size="small"
          scroll={{ x: 1000 }}
          pagination={{
            current: page,
            onChange: setPage,
            pageSize: 8,
            showSizeChanger: false,
            hideOnSinglePage: true,
            showTotal: (total, range) => `${range[0]}–${range[1]} of ${total}`,
          }}
          locale={{
            emptyText: (
              <Empty
                image={Empty.PRESENTED_IMAGE_SIMPLE}
                description="No items match the selected filters"
              />
            ),
          }}
        />
        <div className="wb-footer">
          Matching items: {rows.length} · total in response: {run.page.total}
        </div>
      </section>
      <ItemDrawer
        run={run}
        row={currentSelection || (selected && { ...selected, actions: [] })}
        stale={Boolean(selected && !currentSelection)}
        onClose={() => {
          setSelected(null);
          setTrail([]);
        }}
        onCommand={onCommand}
        onNavigate={navigate}
        onBack={
          trail.length
            ? () => {
                setSelected(trail[trail.length - 1]);
                setTrail((previous) => previous.slice(0, -1));
              }
            : undefined
        }
      />
    </div>
  );
}

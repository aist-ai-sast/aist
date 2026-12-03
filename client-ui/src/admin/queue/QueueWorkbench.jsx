import React, { useEffect, useRef, useState } from "react";
import {
  Alert,
  Button,
  Empty,
  Input,
  Select,
  Space,
  Table,
  Tabs,
  Tag,
  Tooltip,
} from "antd";
import {
  DownOutlined,
  SearchOutlined,
  ThunderboltOutlined,
} from "@ant-design/icons";
import { QueueAction, QueueItemActions } from "./QueueActions.jsx";
import { Icon, ItemDrawer, Status, shade, term, title } from "./ItemDrawer.jsx";
import { TokenBars } from "./TokenBars.jsx";
import "./workbench.css";

const matches = (row, selection) =>
  Object.entries(selection || {}).every(([facet, value]) =>
    row.presentation?.facets?.[facet]?.includes(value),
  );
const value = (count) => (count == null ? "—" : count);

// Port of the accepted QueueWorkbench: only the data source and command callbacks change.
export default function QueueWorkbench({ run, onCommand, header }) {
  const presentation = run.page.presentation;
  const sequence = useRef(null);
  const [chosen, setChosen] = useState(),
    [collection, setCollection] = useState(),
    [scope, setScope] = useState(),
    [group, setGroup] = useState(),
    [result, setResult] = useState(),
    [status, setStatus] = useState(),
    [query, setQuery] = useState(""),
    [page, setPage] = useState(1),
    [selected, setSelected] = useState(null),
    [trail, setTrail] = useState([]),
    [showTokens, setShowTokens] = useState(true);
  const items = run.page.items;
  const currentSelection =
    selected && items.find((item) => item.item_id === selected.item_id);
  const phases = presentation?.phases || run.descriptor.vocabulary.phase || [];
  const phase = phases.find(
    (p) =>
      p.id === (chosen === undefined ? presentation?.default_phase_id : chosen),
  );
  useEffect(() => {
    const container = sequence.current;
    if (!container) return;
    const reveal = () => {
      const selectedPhase = container.querySelector('[aria-pressed="true"]');
      if (!selectedPhase || container.scrollWidth <= container.clientWidth)
        return;
      const bounds = container.getBoundingClientRect();
      const item = selectedPhase.getBoundingClientRect();
      container.scrollLeft +=
        item.left - bounds.left - (bounds.width - item.width) / 2;
    };
    const observer = new ResizeObserver(reveal);
    observer.observe(container);
    reveal();
    return () => observer.disconnect();
  }, [phase?.id]);
  const collections = presentation?.collections || [];
  const selectedCollection = collections.find(
    (c) =>
      c.id ===
      (collection === undefined
        ? presentation?.default_collection_id
        : collection),
  );
  const scopes = phase?.collections || [];
  const selectedScope = scopes.find(
    (c) =>
      c.id === (scope === undefined ? phase?.default_collection_id : scope),
  );
  const groups =
    phase?.groups ||
    presentation?.groups ||
    run.descriptor.vocabulary.contract ||
    [];
  const statuses =
    phase?.counts ||
    presentation?.counts ||
    run.descriptor.vocabulary.status ||
    [];
  const selectedGroup = groups.find((g) => g.id === group);
  const selectedStatus =
    status !== undefined && phase?.remaining?.id === status
      ? phase.remaining
      : statuses.find((item) => item.id === status);
  const filters = [
    selectedCollection,
    selectedScope,
    selectedGroup,
    selectedStatus,
    phase?.results?.find((r) => r.id === result),
  ].filter(Boolean);
  const claimed = items.filter((row) =>
    presentation
      ? presentation.active_item_ids?.includes(row.item_id)
      : run.descriptor.execution?.claim_statuses?.includes(row.status),
  );
  const controls = items.filter((row) =>
    presentation?.control_item_ids?.includes(row.item_id),
  );
  const missingFilter =
    (status !== undefined && !selectedStatus) ||
    (group !== undefined && !groups.some((filter) => filter.id === group)) ||
    (result !== undefined &&
      !phase?.results?.some((filter) => filter.id === result));
  const rows = items.filter(
    (row) =>
      !missingFilter &&
      (!phase || row.phase === phase.id) &&
      (!selectedStatus ||
        selectedStatus.selection ||
        row.status === selectedStatus.id) &&
      (!selectedGroup ||
        selectedGroup.selection ||
        row.agent_contract === selectedGroup.id) &&
      filters.every((filter) => matches(row, filter.selection)) &&
      JSON.stringify(row)
        .toLocaleLowerCase()
        .includes(query.toLocaleLowerCase()),
  );
  const inspect = (row) => {
    setTrail([]);
    setSelected(row);
  };
  const navigate = (row) => {
    setTrail((previous) => [...previous, selected]);
    setSelected(row);
  };
  const reset = () => {
    setScope(undefined);
    setGroup(undefined);
    setResult(undefined);
    setStatus(undefined);
    setQuery("");
    setPage(1);
  };
  const choose = (id) => {
    setChosen(id);
    setCollection(undefined);
    reset();
  };
  const command = (action, itemId) => onCommand(action, itemId);
  const selectedRows = (selection) => {
    reset();
    setScope(null);
    setCollection(null);
    setStatus(selection);
  };
  const columns = [
    {
      title: "Job and result",
      key: "work",
      render: (_, row) => (
        <div className="wb-job">
          <Button type="link" onClick={() => inspect(row)}>
            {title(row)}
          </Button>
          <div className="wb-job-meta">
            <span>
              {term(run, "contract", row.agent_contract).label ||
                row.executor ||
                term(run, "kind", row.type).label}
            </span>
            {row.parent_job_id && (
              <Tooltip title={row.parent_job_id}>
                <Button
                  type="link"
                  size="small"
                  disabled={
                    !items.some(
                      (parent) => parent.item_id === row.parent_job_id,
                    )
                  }
                  onClick={() =>
                    inspect(
                      items.find(
                        (parent) => parent.item_id === row.parent_job_id,
                      ),
                    )
                  }
                >
                  Parent ↗
                </Button>
              </Tooltip>
            )}
            {(row.presentation?.results || []).map((verdict, index) => (
              <Tooltip key={index} title={verdict.help}>
                <Tag
                  bordered={false}
                  data-verdict={verdict.id}
                  style={{ color: shade(verdict) }}
                  icon={<Icon name={verdict.icon} />}
                >
                  {verdict.label}
                </Tag>
              </Tooltip>
            ))}
          </div>
        </div>
      ),
    },
    {
      title: "Status",
      key: "state",
      width: 185,
      render: (_, row) => (
        <>
          <Status run={run} row={row} />
          {row.wait_reason && (
            <small className="wb-wait">
              {term(run, "wait", row.wait_reason).label}
            </small>
          )}
        </>
      ),
    },
    ...(!phase ? [{ title: "Phase", dataIndex: "phase", width: 65 }] : []),
    {
      title: "Attempt",
      dataIndex: "attempt",
      width: 82,
      align: "center",
      render: value,
    },
    {
      title: "Actions",
      key: "controls",
      width: 150,
      render: (_, row) => (
        <QueueItemActions
          run={run}
          row={row}
          onOpen={inspect}
          onCommand={command}
          Icon={Icon}
        />
      ),
    },
  ];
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
      <section className="surface wb-sequence">
        <div className="wb-sequence-caption">
          <b>Phase sequence</b>
          <span>DAST order</span>
          <Button
            size="small"
            type={!phase ? "primary" : "default"}
            onClick={() => choose(null)}
          >
            All phases
          </Button>
        </div>
        <div
          className="wb-phases"
          ref={sequence}
          style={{
            gridTemplateColumns: `repeat(${Math.max(phases.length, 1)},minmax(max-content,1fr))`,
          }}
          role="group"
          aria-label="Phases in DAST order"
        >
          {phases.map((item) => (
            <Tooltip
              key={item.id}
              title={
                <>
                  <b>{item.label}</b>
                  {(item.counts || []).map((count) => (
                    <div key={count.id}>
                      {count.label}: {value(count.value)}
                    </div>
                  ))}
                </>
              }
            >
              <button
                data-phase={item.id}
                aria-label={item.label}
                aria-pressed={phase?.id === item.id}
                onClick={() => choose(item.id)}
                className={
                  "wb-phase " +
                  (phase?.id === item.id ? "chosen " : "") +
                  (item.active ? "current" : "")
                }
              >
                <span className="wb-phase-id">
                  {item.id}
                  {item.active && <Icon name="play" />}
                </span>
                <span className="wb-phase-counts">
                  {!item.indicators?.length && <span>—</span>}
                  {(item.indicators || []).map((indicator) => (
                    <span key={indicator.id}>
                      <Icon name={indicator.icon} />
                      {value(indicator.value)}
                    </span>
                  ))}
                </span>
              </button>
            </Tooltip>
          ))}
        </div>
      </section>
      {claimed.length > 0 && (
        <section className="surface wb-active" aria-label="Running jobs">
          <div className="wb-active-heading">
            <h2>
              <Icon name="play" /> Running now <span>{claimed.length}</span>
            </h2>
            <span>All phases · unaffected by the filters below</span>
          </div>
          <div className="wb-active-list">
            {claimed.map((row) => (
              <div
                className="wb-active-job"
                key={row.item_id}
                data-active-job={row.item_id}
              >
                <div className="wb-active-title">
                  <Button type="link" onClick={() => inspect(row)}>
                    {title(row)}
                  </Button>
                  <span className="wb-active-meta">
                    {term(run, "phase", row.phase).label}
                    {row.wait_reason &&
                      " · " + term(run, "wait", row.wait_reason).label}
                  </span>
                </div>
                <Status run={run} row={row} />
                <QueueItemActions
                  run={run}
                  row={row}
                  onOpen={inspect}
                  onCommand={command}
                  Icon={Icon}
                />
              </div>
            ))}
          </div>
        </section>
      )}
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
              {phase ? `Phase ${phase.id} · ${phase.label}` : "All phases"}
            </h2>
          </div>
          <Space wrap>
            {(run.descriptor.run_actions || []).map((action) => (
              <QueueAction
                Icon={Icon}
                key={action.name}
                run={run}
                action={action}
                onClick={(action) => command(action, "")}
              />
            ))}
            {controls.map((row) => (
              <React.Fragment key={row.item_id}>
                <Button onClick={() => inspect(row)}>
                  <Status run={run} row={row} />
                </Button>
                {row.actions.map((action) => (
                  <QueueAction
                    Icon={Icon}
                    key={row.item_id + action.name}
                    run={run}
                    action={action}
                    onClick={(action) => command(action, row.item_id)}
                  />
                ))}
              </React.Fragment>
            ))}
          </Space>
        </div>
        {phase && (
          <div className="wb-progress" data-phase-summary={phase.id}>
            <Button
              className="wb-remaining"
              disabled={!phase.remaining?.selection}
              onClick={() => selectedRows(phase.remaining.id)}
            >
              <Icon name={phase.remaining?.icon || "clock"} />
              {phase.remaining?.label || "Remaining in phase"}{" "}
              <b>{value(phase.remaining?.value)}</b>
            </Button>
            <span className="wb-phase-total">{phase.total_label}</span>
            <div className="wb-statuses">
              {(phase.counts || []).map((count) => (
                <Button
                  key={count.id}
                  size="small"
                  type="text"
                  disabled={!count.selection}
                  onClick={() => selectedRows(count.id)}
                  icon={
                    <Icon name={count.icon} style={{ color: shade(count) }} />
                  }
                >
                  {count.label} <b>{value(count.value)}</b>
                </Button>
              ))}
            </div>
            {phase.help && (
              <Tooltip title={phase.help}>
                <Icon name="alert" />
              </Tooltip>
            )}
          </div>
        )}
        {!!phase?.results?.length && (
          <div
            className="wb-verdicts"
            role="group"
            aria-label="Selected phase results"
          >
            <span>Phase results</span>
            {phase.results.map((verdict) => (
              <Button
                key={verdict.id}
                size="small"
                aria-pressed={result === verdict.id}
                data-result-filter={verdict.id}
                style={{ color: shade(verdict) }}
                icon={<Icon name={verdict.icon} />}
                onClick={() => {
                  reset();
                  setScope(null);
                  setCollection(null);
                  setResult(result === verdict.id ? undefined : verdict.id);
                }}
              >
                {verdict.label} · {value(verdict.value)}
              </Button>
            ))}
          </div>
        )}
        <div className="wb-tokens">
          <Button
            type="text"
            icon={<ThunderboltOutlined aria-hidden />}
            onClick={() => setShowTokens((open) => !open)}
            aria-expanded={showTokens}
          >
            Tokens{phase ? " · phase " + phase.id : ""}
            <DownOutlined aria-hidden rotate={showTokens ? 180 : 0} />
          </Button>
          {!phase?.metrics && (
            <span className="wb-token-preview">No summary provided</span>
          )}
          {phase?.sample && (
            <Tooltip title={phase.sample.help}>
              <Tag>{phase.sample.label}</Tag>
            </Tooltip>
          )}
        </div>
        {showTokens && phase?.metrics && (
          <div className="wb-token-expanded">
            <div className="wb-token-pair">
              {phase.metrics.map((metric) => (
                <section key={metric.id}>
                  <TokenBars group={metric} />
                </section>
              ))}
            </div>
            <div className="wb-token-caption">{phase.metrics_help}</div>
          </div>
        )}
        {collections.length > 0 && (
          <div className="wb-kind">
            <Tabs
              activeKey={selectedCollection?.id}
              onChange={(id) => {
                setCollection(id);
                setChosen(null);
                reset();
                setScope(null);
              }}
              items={collections.map((item) => ({
                key: item.id,
                label: (
                  <Space>
                    <Icon name={item.icon} />
                    {item.label} · {value(item.value)}
                  </Space>
                ),
              }))}
            />
          </div>
        )}
        {scopes.length > 0 && (
          <div className="wb-groups" role="group" aria-label="List scope">
            {scopes.map((item) => (
              <Button
                key={item.id}
                size="small"
                type={selectedScope?.id === item.id ? "primary" : "default"}
                onClick={() => {
                  reset();
                  setScope(item.id);
                }}
              >
                {item.label} · {value(item.value)}
              </Button>
            ))}
            {selectedScope?.help && (
              <span className="wb-hidden-tech">{selectedScope.help}</span>
            )}
          </div>
        )}
        <div className="wb-filters">
          <Input
            value={query}
            aria-label="Search queue"
            placeholder="Find a job, result, ID or parent"
            prefix={<SearchOutlined aria-hidden />}
            allowClear
            onChange={(event) => {
              setQuery(event.target.value);
              setPage(1);
            }}
          />
          <Select
            value={status}
            allowClear
            placeholder="All statuses"
            aria-label="Status filter"
            onChange={(id) => {
              setStatus(id);
              setPage(1);
            }}
            options={statuses.map((item) => ({
              value: item.id,
              label: item.label,
            }))}
          />
          <Select
            value={group}
            allowClear
            placeholder="All work types"
            aria-label="Work type"
            onChange={(id) => {
              setGroup(id);
              setPage(1);
            }}
            options={groups.map((item) => ({
              value: item.id,
              label:
                item.label +
                (item.value == null ? "" : " · " + value(item.value)),
            }))}
          />
          {(status || query || group || result) && (
            <Button onClick={reset}>Reset</Button>
          )}
        </div>
        <Table
          rowKey="item_id"
          onRow={(row) => ({ "data-job-id": row.item_id })}
          dataSource={rows}
          columns={columns}
          size="small"
          scroll={{ x: 850 }}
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
        onCommand={command}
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

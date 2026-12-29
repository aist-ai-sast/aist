import React, { useEffect, useRef, useState } from "react";
import { Button, Input, Select, Space, Tabs, Tag, Tooltip } from "antd";
import {
  DownOutlined,
  SearchOutlined,
  ThunderboltOutlined,
} from "@ant-design/icons";
import { QueueItemActions } from "./QueueActions.jsx";
import { Icon, KIND, Status, shade, term, title } from "./terms.jsx";
import { TokenBars } from "./TokenBars.jsx";
import { MeasureButton, SpendMeasures } from "./QueueSpend.jsx";

export const value = (count) => (count == null ? "—" : count);

// Shown in place of the phase's remaining work when DAST reports none.
const NO_REMAINING = { id: "open", label: "Remaining in phase", icon: "clock" };

/** The run's phases in DAST order, the chosen one kept in view, with the run's token spend. */
export function PhaseSequence({ run, selection }) {
  const { phases, phase, choosePhase, chooseRunMeasure } = selection;
  const sequence = useRef(null);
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
  return (
    <section className="surface wb-sequence">
      <div className="wb-sequence-caption">
        <b>Phase sequence</b>
        <span>DAST order</span>
        <Button
          size="small"
          type={!phase ? "primary" : "default"}
          onClick={() => choosePhase(null)}
        >
          All phases
        </Button>
        <SpendMeasures
          spend={run.page.presentation?.spend}
          label="Run token spend"
          onSelect={chooseRunMeasure}
        />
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
                <div>{term(run, KIND.phase, item.id).help}</div>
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
              onClick={() => choosePhase(item.id)}
              className={
                "wb-phase " +
                (phase?.id === item.id ? "chosen " : "") +
                (item.active ? "current" : "")
              }
            >
              <span className="wb-phase-name">
                <Icon name={item.icon} />
                {item.label}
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
  );
}

/** The jobs running now across every phase, unaffected by the table's filters. */
export function RunningJobs({ run, rows, onOpen, onCommand }) {
  if (!rows.length) return null;
  return (
    <section className="surface wb-active" aria-label="Running jobs">
      <div className="wb-active-heading">
        <h2>
          <Icon name="play" /> Running now <span>{rows.length}</span>
        </h2>
        <span>All phases · unaffected by the filters below</span>
      </div>
      <div className="wb-active-list">
        {rows.map((row) => (
          <div
            className="wb-active-job"
            key={row.item_id}
            data-active-job={row.item_id}
          >
            <div className="wb-active-title">
              <Button type="link" onClick={() => onOpen(row)}>
                {title(row)}
              </Button>
              <span className="wb-active-meta">
                {term(run, KIND.phase, row.phase).label}
                {row.wait_reason &&
                  " · " + term(run, KIND.wait, row.wait_reason).label}
              </span>
            </div>
            <Status run={run} row={row} />
            <QueueItemActions
              run={run}
              row={row}
              onOpen={onOpen}
              onCommand={onCommand}
            />
          </div>
        ))}
      </div>
    </section>
  );
}

/** The chosen phase's remaining and unfinished work, its status counts and its results. */
export function PhaseProgress({ selection }) {
  const { phase, result, chooseMeasure, toggleResult } = selection;
  if (!phase) return null;
  return (
    <>
      <div className="wb-progress" data-phase-summary={phase.id}>
        {[phase.remaining || NO_REMAINING, phase.not_run]
          .filter(Boolean)
          .map((measure) => (
            <MeasureButton
              key={measure.id}
              measure={measure}
              onSelect={chooseMeasure}
              className="wb-remaining"
              size="middle"
              type="default"
            />
          ))}
        <span className="wb-phase-total">{phase.total_label}</span>
        <div className="wb-statuses">
          {(phase.counts || []).map((count) => (
            <MeasureButton
              key={count.id}
              measure={count}
              onSelect={chooseMeasure}
            />
          ))}
        </div>
        {phase.help && (
          <Tooltip title={phase.help}>
            <Icon name="alert" />
          </Tooltip>
        )}
      </div>
      {!!phase.results?.length && (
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
              onClick={() => toggleResult(verdict.id)}
            >
              {verdict.label} · {value(verdict.value)}
            </Button>
          ))}
        </div>
      )}
    </>
  );
}

/** The chosen phase's token figures and charts, as DAST measured them. */
export function TokenPanel({ selection }) {
  const { phase, chooseMeasure } = selection;
  const [open, setOpen] = useState(true);
  return (
    <>
      <div className="wb-tokens">
        <Button
          type="text"
          icon={<ThunderboltOutlined aria-hidden />}
          onClick={() => setOpen((shown) => !shown)}
          aria-expanded={open}
        >
          Tokens{phase ? " · " + phase.label : ""}
          <DownOutlined aria-hidden rotate={open ? 180 : 0} />
        </Button>
        {!phase?.metrics && (
          <span className="wb-token-preview">No summary provided</span>
        )}
        {phase && (
          <SpendMeasures
            spend={phase.spend}
            label={`${phase.label} token spend`}
            onSelect={chooseMeasure}
          />
        )}
        {phase?.sample && (
          <Tooltip title={phase.sample.help}>
            <Tag>{phase.sample.label}</Tag>
          </Tooltip>
        )}
      </div>
      {open && phase?.metrics && (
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
    </>
  );
}

/** The collections, scopes, search and status and work-type pickers that narrow the table. */
export function QueueFilters({ selection }) {
  const {
    collections,
    selectedCollection,
    scopes,
    selectedScope,
    statuses,
    selectedStatus,
    groups,
    status,
    group,
    query,
    filtered,
    reset,
    chooseCollection,
    chooseScope,
    search,
    filterStatus,
    filterGroup,
  } = selection;
  return (
    <>
      {collections.length > 0 && (
        <div className="wb-kind">
          <Tabs
            activeKey={selectedCollection?.id}
            onChange={chooseCollection}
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
              onClick={() => chooseScope(item.id)}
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
          onChange={(event) => search(event.target.value)}
        />
        <Select
          value={status}
          allowClear
          placeholder="All statuses"
          aria-label="Status filter"
          onChange={filterStatus}
          options={[
            ...statuses,
            // A measure chosen above the table, such as Remaining or Retried jobs, reads by its own label.
            ...(selectedStatus && !statuses.includes(selectedStatus)
              ? [selectedStatus]
              : []),
          ].map((item) => ({
            value: item.id,
            label: item.label,
          }))}
        />
        <Select
          value={group}
          allowClear
          placeholder="All work types"
          aria-label="Work type"
          onChange={filterGroup}
          options={groups.map((item) => ({
            value: item.id,
            label:
              item.label + (item.value == null ? "" : " · " + value(item.value)),
          }))}
        />
        {filtered && <Button onClick={reset}>Reset</Button>}
      </div>
    </>
  );
}

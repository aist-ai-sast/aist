import React from "react";
import { Button, Tooltip } from "antd";
import { Icon, shade } from "./ItemDrawer.jsx";
import { TokenFigures } from "./TokenBars.jsx";
import { formatCompactTokens, formatCount } from "../../lib/dastRun";

/** Whether a DAST measure names the rows it counts, so choosing it can select them. */
export const selects = (measure) =>
  Object.keys(measure?.selection || {}).length > 0;

/**
 * One DAST count — remaining work, a status, retried jobs — as a control that selects the rows it
 * counts through `onSelect`; disabled when the measure names no rows. The count is shown exactly.
 */
export function MeasureButton({
  measure,
  onSelect,
  className,
  size = "small",
  type = "text",
}) {
  return (
    <Tooltip title={measure.help}>
      <Button
        size={size}
        type={type}
        className={className}
        data-measure={measure.id}
        disabled={!selects(measure)}
        onClick={() => onSelect(measure.id)}
        icon={<Icon name={measure.icon} style={{ color: shade(measure) }} />}
      >
        {measure.label} <b>{formatCount(measure.value) ?? "—"}</b>
      </Button>
    </Tooltip>
  );
}

/**
 * The spend DAST publishes for a phase or a run, as it labels it: its job counts select their rows
 * like the phase's other counts, and its token figures read as compact figures.
 */
export function SpendMeasures({ spend, onSelect, label }) {
  if (!spend?.measures?.length) return null;
  return (
    <div className="wb-spend" role="group" aria-label={label}>
      {spend.measures.map((measure) =>
        selects(measure) ? (
          <MeasureButton key={measure.id} measure={measure} onSelect={onSelect} />
        ) : (
          <Tooltip key={measure.id} title={measure.help}>
            <span className="wb-spend-figure" data-measure={measure.id}>
              <Icon name={measure.icon} style={{ color: shade(measure) }} />{" "}
              {measure.label} <b>{formatCompactTokens(measure.value) ?? "—"}</b>
            </span>
          </Tooltip>
        ),
      )}
    </div>
  );
}

/** A job's tokens as DAST totals them, with a bar of how its accepted, running and discarded attempts share them. */
export function TokenSplitCell({ tokens }) {
  if (!tokens || tokens.total == null) return <span className="muted">—</span>;
  const width = (part) =>
    tokens.total > 0 ? `${(100 * (part || 0)) / tokens.total}%` : "0%";
  return (
    <div className="wb-token-split" data-tokens-total={tokens.total}>
      <TokenFigures tokens={tokens} />
      <div className="wb-token-split-bar" aria-hidden="true">
        <span className="wb-token-accepted" style={{ width: width(tokens.accepted) }} />
        <span className="wb-token-running" style={{ width: width(tokens.running) }} />
        <span className="wb-token-rejected" style={{ width: width(tokens.discarded) }} />
      </div>
    </div>
  );
}

import React, { useState } from "react";
import { Button, Space } from "antd";
import { KIND, Term } from "./terms.jsx";
import { TokenBars } from "./TokenBars.jsx";

/** One attempt's usage laid out as its phase's token metrics, so every token chart on the page reads alike. */
function sessionMetrics(metrics, usage) {
  return (metrics || []).map((metric) => ({
    ...metric,
    values: metric.values.map((entry) => ({
      ...entry,
      value: usage?.[entry.id] ?? null,
    })),
  }));
}

/** A job's attempts, one per DAST session, each with how it ended and what it spent. */
export function SessionAttempts({ run, row }) {
  const [open, setOpen] = useState(null);
  if (!row.sessions?.length) return null;
  const metrics = run.page.presentation?.phases?.find(
    (phase) => phase.id === row.phase,
  )?.metrics;
  return (
    <section className="wb-attempts" aria-label="Attempts">
      <h3>Attempts</h3>
      {row.sessions.map((session) => {
        const key = `${session.session_id}:${session.agent_id || ""}`;
        const expanded = open === key;
        return (
          <div className="wb-attempt" key={key} data-attempt={session.attempt}>
            <Button
              type="text"
              block
              className="wb-attempt-row"
              aria-expanded={expanded}
              disabled={!metrics?.length}
              onClick={() => setOpen(expanded ? null : key)}
            >
              <Space>
                <b>Attempt {session.attempt}</b>
                {session.usage?.calls != null && (
                  <span className="muted">{session.usage.calls} calls</span>
                )}
                {session.agent_id && (
                  <span className="muted">{session.agent_type || "agent"}</span>
                )}
                {session.outcome && (
                  <Term run={run} kind={KIND.attemptOutcome} id={session.outcome} />
                )}
              </Space>
            </Button>
            {expanded && (
              <div className="wb-token-pair">
                {sessionMetrics(metrics, session.usage).map((metric) => (
                  <section key={metric.id}>
                    <TokenBars group={metric} />
                  </section>
                ))}
              </div>
            )}
          </div>
        );
      })}
    </section>
  );
}

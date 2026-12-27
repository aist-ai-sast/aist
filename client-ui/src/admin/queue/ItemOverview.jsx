import React from "react";
import { Alert, Collapse, Empty, Space, Typography } from "antd";
import { ApartmentOutlined } from "@ant-design/icons";
import { CardSections } from "./CardSections.jsx";
import { Fields } from "./Fields.jsx";
import { SessionAttempts } from "./SessionAttempts.jsx";
import { KIND, TermTag, term } from "./terms.jsx";
import { TokenFigures } from "./TokenBars.jsx";

const { Text, Paragraph } = Typography;

function FactStrip({ run, row }) {
  return (
    <div className="fact-strip">
      <span>
        Attempt <b>{row.attempt}</b>
      </span>
      <span>
        Sessions <b>{row.session_count}</b>
      </span>
      {row.tokens?.total != null && (
        <span>
          Tokens <TokenFigures tokens={row.tokens} />
        </span>
      )}
      <span>
        {term(run, KIND.contract, row.agent_contract).label || row.executor}
      </span>
    </div>
  );
}

function WaitReason({ run, row }) {
  if (!row.wait_reason) return null;
  const reason = term(run, KIND.wait, row.wait_reason);
  return <Alert showIcon message={reason.label} description={reason.help} />;
}

function Result({ run, subject }) {
  const { item, conclusion, status, role, ...rest } = subject;
  const verdict = term(run, KIND.verdictStatus, status);
  return (
    <section className="result">
      <Space wrap>
        <TermTag
          term={{ ...verdict, label: verdict.label || "No verdict" }}
        />
        <Text type="secondary">{term(run, KIND.subjectRole, role).label}</Text>
      </Space>
      <h4>{item}</h4>
      <Paragraph>
        {conclusion || "No conclusion has been provided yet."}
      </Paragraph>
      <Fields value={rest} />
    </section>
  );
}

function Results({ run, row }) {
  return (
    <>
      <h3>Results</h3>
      {row.work_subjects?.length ? (
        row.work_subjects.map((subject, index) => (
          <Result key={index} run={run} subject={subject} />
        ))
      ) : (
        <Empty
          image={Empty.PRESENTED_IMAGE_SIMPLE}
          description="No result provided"
        />
      )}
    </>
  );
}

function Dependencies({ row }) {
  return (
    <Collapse
      items={[
        {
          key: "links",
          label: (
            <Space>
              <ApartmentOutlined aria-hidden="true" />
              Inputs and dependencies
            </Space>
          ),
          children: (
            <Fields
              value={{
                scope: row.scope,
                inputs: row.inputs,
                plan_rows: row.plan_rows,
                required_outputs: row.required_outputs,
                concurrency_key: row.concurrency_key,
                parent_job_id: row.parent_job_id,
                dependent_jobs: row.dependent_jobs,
              }}
            />
          ),
        },
      ]}
    />
  );
}

/** What a row is, how it went and what it found: the drawer's first tab. */
export function ItemOverview({ run, row, onNavigate }) {
  return (
    <>
      <FactStrip run={run} row={row} />
      <SessionAttempts run={run} row={row} />
      <WaitReason run={run} row={row} />
      <CardSections
        key={row.item_id}
        run={run}
        row={row}
        onNavigate={onNavigate}
      />
      <Results run={run} row={row} />
      <h3>DAST objective</h3>
      <Paragraph className="objective">
        {row.objective || "No description provided"}
      </Paragraph>
      {row.operator_note && (
        <Alert
          showIcon
          message="Operator note"
          description={row.operator_note}
        />
      )}
      <Dependencies row={row} />
    </>
  );
}

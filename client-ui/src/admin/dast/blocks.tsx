import {
  CheckCircleOutlined, CloudServerOutlined, InfoCircleOutlined, RocketOutlined, SendOutlined, StopOutlined, TeamOutlined, WarningFilled,
} from "@ant-design/icons";
import { Alert, Card, Descriptions, Flex, Input, Steps, Table, Tag, Typography, type AlertProps, type TableColumnType } from "antd";
import { Component, useMemo, useState, type ReactNode } from "react";
import { ONBOARDING_KIND, type OnboardingBlock } from "../../lib/dastOnboarding";
import { FileChanges, type FileChange } from "./FileChanges";

type Row = Record<string, unknown>;
type Fact = { icon: string; title: string; value: string; detail: string };
type Point = { title: string; detail: string; importance: "decision" | "note" };
type Stage = { title: string; detail: string; state: "done" | "active" | "waiting" | "failed" };

const LONG_TEXT = 90;
const SEARCHABLE_ROWS = 10;
const FILTER_CHOICES = 12;
const STAGE_STATUS: Record<string, "finish" | "process" | "error"> = { done: "finish", active: "process", failed: "error" };
const FACT_ICONS: Record<string, ReactNode> = {
  publication: <SendOutlined />, checks: <CheckCircleOutlined />, stands: <CloudServerOutlined />,
  launch: <RocketOutlined />, accounts: <TeamOutlined />, exclusions: <StopOutlined />,
};

function text(value: unknown): string {
  if (value === null || value === undefined) return "";
  return typeof value === "object" ? JSON.stringify(value) : String(value);
}

/** Any value DAST sends, as inert text. */
export function Value({ value }: { value: unknown }) {
  if (Array.isArray(value)) return <ul>{value.map((item, index) => <li key={index}><Value value={item} /></li>)}</ul>;
  if (value && typeof value === "object")
    return (
      <Descriptions
        size="small"
        column={1}
        items={Object.entries(value).map(([key, item]) => ({ key, label: key, children: <Value value={item} /> }))}
      />
    );
  return <span className="dast-text">{text(value)}</span>;
}

/** Values are columns; what is nested, long or the same in every row opens in full with the row. */
function Records({ block, rows }: { block: OnboardingBlock; rows: Row[] }) {
  const [query, setQuery] = useState("");
  const named = useMemo(() => Array.isArray(block.columns) ? block.columns
    : Object.entries(block.columns).map(([key, label]) => ({ key, label })), [block.columns]);
  const { columns, details } = useMemo(() => {
    const shown: TableColumnType<Row>[] = [];
    const folded: { key: string; label: string }[] = [];
    for (const { key, label } of named) {
      const values = [...new Set(rows.map((row) => text(row[key])))];
      const nested = rows.some((row) => row[key] !== null && typeof row[key] === "object");
      const long = values.some((value) => value.length > LONG_TEXT);
      const single = nested || (rows.length > 1 && values.length === 1);
      if (single || long) folded.push({ key, label });
      // One long column says what a row is about; more would leave no room for any.
      if (!single && (!long || !shown.some((column) => column.width))) shown.push({
        key,
        title: label,
        dataIndex: key,
        width: long ? "55%" : undefined,
        render: (value: unknown) => long
          ? <Typography.Paragraph className="dast-cell" ellipsis={{ rows: 4 }}>{text(value)}</Typography.Paragraph>
          : text(value),
        sorter: (left: Row, right: Row) => text(left[key]).localeCompare(text(right[key])),
        ...(values.length <= FILTER_CHOICES && values.length < rows.length ? {
          filters: values.sort().map((value) => ({ text: value, value })),
          onFilter: (value: unknown, row: Row) => text(row[key]) === value,
        } : {}),
      });
    }
    return { columns: shown, details: folded };
  }, [named, rows]);
  const needle = query.trim().toLowerCase();
  const matching = rows
    .map((row, index) => ({ row, index }))
    .filter(({ row }) => !needle || named.some(({ key }) => text(row[key]).toLowerCase().includes(needle)))
    .map(({ row, index }) => ({ ...row, "\0row": index }));
  return (
    <Flex vertical gap={12}>
      {rows.length > SEARCHABLE_ROWS && (
        <Input.Search allowClear placeholder="Search" aria-label={`Search ${block.title || block.tab || "records"}`}
          value={query} onChange={(event) => setQuery(event.target.value)} />
      )}
      <Table<Row>
        className="dast-table"
        size="small"
        rowKey={"\0row"}
        columns={columns}
        dataSource={matching}
        pagination={false}
        expandable={details.length ? {
          expandRowByClick: true,
          expandedRowRender: (row) => (
            <Descriptions size="small" column={1}
              items={details.map(({ key, label }) => ({ key, label, children: <Value value={row[key]} /> }))} />
          ),
        } : undefined}
      />
    </Flex>
  );
}

function Facts({ description, items }: { description: string; items: Fact[] }) {
  return (
    <Flex vertical gap={14}>
      {description && <Typography.Paragraph className="dast-text dast-lead">{description}</Typography.Paragraph>}
      <div className="dast-facts">
        {items.map((item) => (
          <Card key={item.icon} size="small">
            <Card.Meta
              avatar={FACT_ICONS[item.icon] ?? <InfoCircleOutlined />}
              title={item.title}
              description={<><strong>{item.value}</strong>{item.detail && <div>{item.detail}</div>}</>}
            />
          </Card>
        ))}
      </div>
    </Flex>
  );
}

function Points({ points }: { points: Point[] }) {
  return (
    <Flex vertical gap={10}>
      {points.map((point, index) => (
        <Card key={index} size="small">
          <Card.Meta
            avatar={point.importance === "decision" ? <WarningFilled className="dast-attention" /> : <InfoCircleOutlined />}
            title={<span className="dast-text">{point.title}</span>}
            description={point.detail && (
              <Typography.Paragraph className="dast-text" ellipsis={{ rows: 2, expandable: "collapsible", symbol: (open) => open ? "Less" : "More" }}>
                {point.detail}
              </Typography.Paragraph>
            )}
          />
        </Card>
      ))}
    </Flex>
  );
}

/** The one form every message above the proposal takes: a heading and its text on the same line. */
export function NoticeLine({ type, title, lines }: { type: AlertProps["type"]; title: string; lines: string[] }) {
  return <Alert showIcon type={type} className="dast-notice" message={<><strong>{title}</strong> {lines.filter(Boolean).map((line) => line.replace(/\.$/, "")).join(" · ")}</>} />;
}

const isRow = (value: unknown): value is Row => typeof value === "object" && value !== null && !Array.isArray(value);
const isRows = (value: unknown): value is Row[] => Array.isArray(value) && value.every(isRow);

/** A value that does not have its kind's shape is still shown, as plain text. */
function content(block: OnboardingBlock, value: unknown): ReactNode {
  if (isRows(value))
    switch (block.kind) {
      case ONBOARDING_KIND.TABLE:
      case ONBOARDING_KIND.CHECKS: return <Records block={block} rows={value} />;
      case ONBOARDING_KIND.POINTS: return <Points points={value as Point[]} />;
      case ONBOARDING_KIND.FILES: return <FileChanges files={value as FileChange[]} />;
      case ONBOARDING_KIND.STAGES: return (
        <Steps size="small" items={(value as Stage[]).map(({ title, detail, state }) => ({
          title, description: detail, status: STAGE_STATUS[state] ?? "wait",
        }))} />
      );
    }
  if (isRow(value) && block.kind === ONBOARDING_KIND.FACTS && isRows(value.items))
    return <Facts description={text(value.description)} items={value.items as Fact[]} />;
  return <Value value={value} />;
}

/** Keeps a block that cannot be drawn to itself, and tries again when its value changes. */
class BlockBoundary extends Component<{ name: string; value: unknown; children: ReactNode }, { failed: boolean }> {
  state = { failed: false };

  static getDerivedStateFromError() {
    return { failed: true };
  }

  componentDidUpdate(previous: { value: unknown }) {
    if (this.state.failed && previous.value !== this.props.value) this.setState({ failed: false });
  }

  render() {
    return this.state.failed
      ? <Alert type="error" message={`${this.props.name} could not be displayed`} description="The rest of this conversation still works." />
      : this.props.children;
  }
}

export function Block({ block, value }: { block: OnboardingBlock; value: unknown }) {
  return (
    <BlockBoundary name={block.title || block.tab || block.id} value={value}>
      {block.kind === ONBOARDING_KIND.NOTICE && isRow(value) ?
        <NoticeLine type={value.level === "error" ? "error" : "info"} title={block.title}
          lines={[text(value.reason), text(value.done), text(value.next)]} />
       : (
        <section aria-label={block.title || block.tab} data-block={block.id}>
          {block.title && block.kind !== ONBOARDING_KIND.STAGES && <Typography.Title level={5}>{block.title}</Typography.Title>}
          {content(block, value)}
        </section>
      )}
    </BlockBoundary>
  );
}

export function TabLabel({ title, blocks }: { title: string; blocks: OnboardingBlock[] }) {
  const count = blocks.reduce((total, block) => total + (block.count ?? 0), 0);
  return <>{title}{count > 0 && <Tag bordered={false} className="dast-count">{count}</Tag>}</>;
}

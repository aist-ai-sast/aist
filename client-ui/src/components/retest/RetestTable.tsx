import { PlusOutlined, ToolOutlined, UndoOutlined } from "@ant-design/icons";
import { Button, Input, Select, Table, Tag, Typography } from "antd";

import { SEVERITY_TAG_COLORS } from "../../lib/badgeStyles";
import type { RetestRow } from "../../lib/retestPreview";
import type { OwnChoice, RetestEdits } from "./retestPlan";

type Props = {
  rows: RetestRow[];
  /** False for findings re-tested in the source: they are checked where they were found. */
  addressable: boolean;
  edits: RetestEdits;
  onEdit: (change: (edits: RetestEdits) => RetestEdits) => void;
};

/** The field for where to check one finding; empty leaves it to be checked where it was found. */
export function RetestAddresses({ row, value = [], onChange }: { row: RetestRow; value?: string[]; onChange: (addresses: string[]) => void }) {
  return (
    <Select mode="tags" aria-label={`Where to check ${row.title}`} placeholder="Where it was found" suffixIcon={null}
      style={{ width: "100%" }} tokenSeparators={[",", " "]} notFoundContent={null} value={value}
      options={row.places.map((address) => ({ value: address }))}
      onChange={(addresses: string[]) => onChange(addresses.map((address) => address.trim()).filter(Boolean))} />
  );
}

export function RetestFinding({ row }: { row: RetestRow }) {
  return (
    <div style={{ display: "flex", gap: 10, alignItems: "baseline", minWidth: 0 }}>
      <Tag color={SEVERITY_TAG_COLORS[row.severity]} style={{ width: 64, flexShrink: 0, textAlign: "center", margin: 0 }}>
        {row.severity}
      </Tag>
      <div style={{ minWidth: 0 }}>
        <div>{row.title}</div>
        <Typography.Text type="secondary" style={{ overflowWrap: "anywhere" }}>{row.addresses.join(", ")}</Typography.Text>
        {row.refusal ? <div><Typography.Text type="danger">{row.refusal}</Typography.Text></div> : null}
      </div>
    </div>
  );
}

/** The findings to re-test; one that differs from the others opens for its own address and note. */
export default function RetestTable({ rows, addressable, edits, onEdit }: Props) {
  const own = (row: RetestRow): OwnChoice | undefined => edits.byFinding[row.finding];
  const setOwn = (row: RetestRow, change: OwnChoice) =>
    onEdit((now) => ({ ...now, byFinding: { ...now.byFinding, [row.finding]: { ...now.byFinding[row.finding], ...change } } }));
  const dropOwn = (row: RetestRow) =>
    onEdit(({ byFinding: { [row.finding]: _dropped, ...byFinding }, ...now }) => ({ ...now, byFinding }));

  const details = (row: RetestRow) => (
    <div style={{ display: "grid", gap: 8 }}>
      {addressable ? (
        <RetestAddresses row={row} value={own(row)?.addresses} onChange={(addresses) => setOwn(row, { addresses })} />
      ) : null}
      <Input aria-label={`Note for ${row.title}`} prefix={<ToolOutlined />} placeholder="Note for this finding"
        value={own(row)?.note ?? ""} onChange={(event) => setOwn(row, { note: event.target.value })} />
    </div>
  );

  return (
    <Table<RetestRow> size="small" pagination={false} showHeader={false} rowKey="finding" dataSource={rows}
      scroll={{ y: "44vh" }}
      expandable={{
        showExpandColumn: false, expandedRowKeys: rows.filter(own).map(({ finding }) => finding), expandedRowRender: details,
      }}
      columns={[{
        render: (_, row) => (
          <div style={{ display: "flex", flexWrap: "wrap", gap: 8, justifyContent: "space-between" }}>
            <div style={{ flex: "1 1 240px", minWidth: 0 }}><RetestFinding row={row} /></div>
            {own(row) ? (
              <Button type="text" size="small" icon={<UndoOutlined />} aria-label={`Remove details for ${row.title}`}
                onClick={() => dropOwn(row)}>Remove details</Button>
            ) : (
              <Button type="text" size="small" icon={<PlusOutlined />} aria-label={`Add details for ${row.title}`}
                onClick={() => setOwn(row, {})}>Add details</Button>
            )}
          </div>
        ),
      }]} />
  );
}

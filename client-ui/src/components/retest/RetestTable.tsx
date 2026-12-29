import { BugOutlined, DownOutlined, EditOutlined, GlobalOutlined, RightOutlined, ToolOutlined, UndoOutlined } from "@ant-design/icons";
import { AutoComplete, Button, Input, Space, Table, Tag, Typography, theme } from "antd";
import { useState } from "react";

import { SEVERITY_TAG_COLORS } from "../../lib/badgeStyles";
import { counted } from "../../lib/counted";
import type { OwnChoice, RetestEdits, RetestGroup, RetestLine } from "./retestPlan";

/** Longer selections open folded, so that every address is seen first. */
const OPEN_UP_TO = 10;

const asOptions = (addresses: string[]) => addresses.map((value) => ({ value }));

type Entry = { key: string; group: RetestGroup; line?: RetestLine; children?: Entry[] };
type Props = {
  groups: RetestGroup[];
  /** False for findings re-tested in the source: they are checked where they were found. */
  addressable: boolean;
  onEdit: (change: (edits: RetestEdits) => RetestEdits) => void;
};

function LineAddress({ line, addressable, onEdit }: Omit<Props, "groups"> & { line: RetestLine }) {
  const { token } = theme.useToken();
  const { key, row, own } = line;
  const setOwn = (change: OwnChoice) =>
    onEdit((edits) => ({ ...edits, byFinding: { ...edits.byFinding, [key]: { ...edits.byFinding[key], ...change } } }));
  const dropOwn = () =>
    onEdit(({ byFinding: { [key]: _dropped, ...byFinding }, ...edits }) => ({ ...edits, byFinding }));
  return (
    <div style={{ display: "grid", gap: 8 }}>
      {addressable ? null : <Typography.Text style={{ overflowWrap: "anywhere" }}>{line.address}</Typography.Text>}
      {own ? (
        <>
          {addressable ? (
            <AutoComplete aria-label={`Address for ${row.title}`} value={line.address} options={asOptions(line.options)}
              onChange={(address) => setOwn({ address })} />
          ) : null}
          <Input aria-label={`What was fixed for ${row.title}`} prefix={<ToolOutlined />}
            placeholder="What was fixed, optional" value={own.note ?? ""}
            onChange={(event) => setOwn({ note: event.target.value })} />
          <Button type="link" size="small" style={{ padding: 0, justifySelf: "start" }} icon={<UndoOutlined />} onClick={dropOwn}>
            Same as the others
          </Button>
        </>
      ) : (
        <Button type="text" size="small" icon={<EditOutlined />} onClick={() => setOwn({})}
          style={{ marginInlineStart: -8, justifySelf: "start", color: token.colorTextSecondary }}
          aria-label={`${addressable ? "Change address or add a note" : "Add a note"} for ${row.title}`}>
          {addressable ? "Change" : "Add a note"}
        </Button>
      )}
      {line.refusal ? <Typography.Text type="danger">{line.refusal}</Typography.Text> : null}
    </div>
  );
}

/** The findings under the service each was found on, with where it will be checked. */
export default function RetestTable({ groups, addressable, onEdit }: Props) {
  const { token } = theme.useToken();
  const [toggled, setToggled] = useState<Record<string, boolean>>({});
  const startsOpen = groups.reduce((sum, group) => sum + group.lines.length, 0) <= OPEN_UP_TO || groups.length === 1;
  const isOpen = (key: string) => toggled[key] ?? startsOpen;
  const entries = groups.map<Entry>((group) => ({
    key: group.key, group, children: group.lines.map((line) => ({ key: line.key, group, line })),
  }));

  const service = ({ key, foundAt, lines }: RetestGroup) => (
    <div>
      <Typography.Text strong style={{ overflowWrap: "anywhere" }}>
        {foundAt || (addressable ? "No address" : "Source code")}
      </Typography.Text>
      <div>
        <Button type="link" size="small" style={{ padding: 0 }} aria-expanded={isOpen(key)}
          icon={isOpen(key) ? <DownOutlined /> : <RightOutlined />}
          onClick={() => setToggled((now) => ({ ...now, [key]: !isOpen(key) }))}>
          {counted(lines.length, "finding")}
        </Button>
      </div>
    </div>
  );
  const finding = ({ row }: RetestLine) => (
    <div style={{ display: "flex", gap: 10, alignItems: "baseline" }}>
      <Tag color={SEVERITY_TAG_COLORS[row.severity]} style={{ width: 64, flexShrink: 0, textAlign: "center", margin: 0 }}>
        {row.severity}
      </Tag>
      <span>{row.title}</span>
    </div>
  );
  const serviceAddress = ({ foundAt, address, options }: RetestGroup) => (
    <AutoComplete aria-label={`Address for ${foundAt || "findings with no address"}`} style={{ width: "100%" }}
      placeholder="Enter the address to check" status={address ? undefined : "error"} value={address}
      options={asOptions(options)}
      onChange={(value) => onEdit((edits) => ({ ...edits, byService: { ...edits.byService, [foundAt]: value } }))} />
  );

  return (
    <Table<Entry> size="small" pagination={false} dataSource={entries} scroll={{ y: "36vh" }}
      onRow={({ line }) => ({ style: line ? undefined : { background: token.colorBgLayout } })}
      expandable={{
        indentSize: 0, expandIcon: () => null, expandedRowKeys: groups.map(({ key }) => key).filter(isOpen),
      }}
      columns={[
        {
          title: <Space size={6}><BugOutlined />Finding</Space>,
          render: (_, { group, line }) => (line ? finding(line) : service(group)),
        },
        {
          title: <Space size={6}><GlobalOutlined />Check at</Space>, width: 360,
          render: (_, { group, line }) => {
            if (line) return <LineAddress line={line} addressable={addressable} onEdit={onEdit} />;
            return addressable ? serviceAddress(group) : null;
          },
        },
      ]} />
  );
}

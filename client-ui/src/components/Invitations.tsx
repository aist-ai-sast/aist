import { useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { Alert, Button, Descriptions, Drawer, Input, Popconfirm, Space, Tag } from "antd";
import { CheckCircleOutlined, ClockCircleOutlined, CloseCircleOutlined, EyeOutlined, MailOutlined, SearchOutlined, SendOutlined, StopOutlined } from "@ant-design/icons";

import { SortableTable } from "../admin/shared/SortableTable";
import { fetchJson, toUserMessage } from "../lib/api";
import { humanize as label } from "../lib/labels";
import { getRoute } from "../lib/routes";
import SelectField from "./SelectField";

type Invitation = {
  id: number; allowed_actions: ("resend" | "revoke")[]; revision: number; email: string; invited_by: string; created: string; expires_at: string;
  access: string; scope: string; status: "pending" | "expired" | "accepted" | "revoked" | "declined"; delivery: "queued" | "sent" | "failed"; decided_by: string; decided_at: string | null;
  project_grants: { project_id: number; role_id: number; role_name: string; name: string }[];
};
type Result = { results: Invitation[]; count: number; page: number };
const date = (value: string) => new Date(value).toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric" });
function badge(value: string) {
  const success = ["accepted", "sent"].includes(value);
  const waiting = ["queued", "pending"].includes(value);
  return <Tag color={success ? "success" : waiting ? "processing" : value === "failed" ? "error" : "default"}
    icon={success ? <CheckCircleOutlined /> : waiting ? <ClockCircleOutlined /> : <CloseCircleOutlined />}>{label(value)}</Tag>;
}

export default function Invitations(props: { orgId: number } | { listUrl: string }) {
  const admin = "listUrl" in props;
  const url = admin ? props.listUrl : getRoute("org_invitations_url", { org_id: props.orgId });
  const [filters, setFilters] = useState({ q: "", status: "", scope: "", ordering: "-invited", page: 1, page_size: 25 });
  const [detail, setDetail] = useState<Invitation>();
  const update = (changes: Partial<typeof filters>) => setFilters((old) => ({ ...old, page: 1, ...changes }));
  const query = new URLSearchParams();
  Object.entries(filters).forEach(([key, value]) => { if (value) query.set(key, String(value)); });
  const list = useQuery({
    queryKey: ["invitations", url, filters],
    staleTime: 0,
    refetchOnWindowFocus: true,
    queryFn: () => fetchJson<Result>(`${url}?${query}`),
  });
  const change = useMutation({
    mutationFn: ({ action, row }: { action: "resend" | "revoke"; row: Invitation }) =>
      fetchJson(url, { method: "POST", body: JSON.stringify({ action, invitation_id: row.id, revision: row.revision }) }),
    onSuccess: async () => { setDetail(undefined); await list.refetch(); },
  });
  const select = (key: "status" | "scope", values: string[], all: string) => (
    <div style={{ minWidth: 160 }}>
      <SelectField appearance={admin ? "admin" : "portal"} label={label(key)} hideLabel
        value={filters[key] || "all"} onChange={(value) => update({ [key]: value === "all" ? "" : value })}
        options={[{ value: "all", label: all }, ...values.map((value) => ({ value, label: label(value) }))]} />
    </div>
  );
  return <section aria-label="Invitations" style={{ minWidth: 0, display: "grid", gap: 16, gridTemplateColumns: "minmax(0,1fr)" }}>
    <Space wrap>
      <Input aria-label="Search email" prefix={<SearchOutlined />} placeholder="Search email" allowClear
        value={filters.q} onChange={(event) => update({ q: event.target.value })} />
      {select("status", ["pending", "accepted", "expired", "revoked", "declined"], "All statuses")}
      {admin && select("scope", ["organization", "platform"], "All scopes")}
    </Space>
    {(list.isError || change.isError) && <Alert type="error" showIcon role="alert" message={toUserMessage(list.error || change.error)}
      action={<Button onClick={() => { change.reset(); void list.refetch(); }}>Refresh</Button>} />}
    {change.isSuccess && <Alert type="success" role="status" showIcon message={change.variables.action === "revoke" ? "Invitation revoked." : "Previous link replaced. Check delivery below."} />}
    <SortableTable<Invitation> className="aist-invitations" rowKey="id" dataSource={list.data?.results ?? []}
      loading={list.isFetching} ordering={filters.ordering} onOrderingChange={(value) => update({ ordering: value || "-invited" })}
      tableLayout="fixed" scroll={{ x: 990 }} locale={{ emptyText: "No invitations found." }}
      pagination={{ total: list.data?.count, current: list.data?.page ?? 1, pageSize: filters.page_size,
        pageSizeOptions: [25, 50, 100], onChange: (page, page_size) => update({ page, page_size }) }}
      columns={[
        { title: "Email", dataIndex: "email", sortKey: "email", width: 212, ellipsis: true },
        { title: admin ? "Scope" : "Access", dataIndex: admin ? "scope" : "access", sortKey: admin ? "scope" : "access", width: 140, ellipsis: true },
        { title: "Invited", dataIndex: "created", sortKey: "invited", width: 125, render: date },
        { title: "Expires", dataIndex: "expires_at", sortKey: "expires", width: 125, render: date },
        { title: "Status", dataIndex: "status", sortKey: "status", width: 126, render: badge },
        { title: "Delivery", dataIndex: "delivery", sortKey: "delivery", width: 124, render: badge },
        { title: "Actions", width: 130, render: (_, row) => <Space size={0}>
          <Button type="text" icon={<EyeOutlined />} aria-label={`Details for ${row.email}`} title="Details" onClick={() => setDetail(row)} />
          {row.allowed_actions.includes("resend") && <Popconfirm title="Replace the invitation link?" description={`Send a new link to ${row.email}. The previous link will stop working.`}
              onConfirm={() => change.mutateAsync({ row, action: "resend" })} okText="Resend">
              <Button type="text" disabled={change.isPending} icon={<SendOutlined />} aria-label={`Resend to ${row.email}`} title="Resend" />
            </Popconfirm>}
          {row.allowed_actions.includes("revoke") && <Popconfirm title="Revoke invitation?" description={`${row.email} will no longer be able to use this link.`}
              onConfirm={() => change.mutateAsync({ row, action: "revoke" })} okText="Revoke" okButtonProps={{ danger: true }}>
              <Button danger type="text" disabled={change.isPending} icon={<StopOutlined />} aria-label={`Revoke for ${row.email}`} title="Revoke" />
            </Popconfirm>}
        </Space> },
      ]} />
    <Drawer title={<><MailOutlined /> Invitation details</>} open={!!detail} onClose={() => setDetail(undefined)}>
      {detail && <Descriptions column={1} layout="vertical" items={[
        { label: "Email", children: detail.email }, { label: "Scope", children: detail.scope },
        { label: "Access", children: detail.access },
        ...detail.project_grants.map((g) => ({ label: g.name, children: g.role_name })),
        { label: "Invited by", children: detail.invited_by }, { label: "Invited", children: new Date(detail.created).toLocaleString() },
        { label: "Expires", children: new Date(detail.expires_at).toLocaleString() },
        { label: "Status", children: badge(detail.status) }, { label: "Delivery", children: badge(detail.delivery) },
        ...(detail.decided_at ? [{ label: label(detail.status), children: [detail.decided_by, new Date(detail.decided_at).toLocaleString()].filter(Boolean).join(" · ") }] : []),
      ]} />}
    </Drawer>
  </section>;
}

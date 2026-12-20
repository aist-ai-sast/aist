import { useEffect, useState } from "react";

import { ConfigProvider, Drawer, Input, Tabs, theme } from "antd";
import { MailOutlined, SearchOutlined, TeamOutlined, SettingOutlined } from "@ant-design/icons";
import { AddUserDialog } from "../components/InitialAccess";
import Invitations from "../components/Invitations";
import PermissionGate from "../components/PermissionGate";
import { ObjectIcons } from "../components/ObjectIcons";
import PageErrorState from "../components/PageErrorState";
import MemberAccess, { useAccessFeedback } from "../components/MemberAccess";
import { getDisplayName } from "../lib/userProfile";
import SelectField from "../components/SelectField";
import { useToast } from "../components/ToastProvider";
import { getRoleBadgeClass, getRoleIcon } from "../lib/roleBadge";
import { useManageableOrgs } from "../lib/queries";
import { type OrgMember, useOrgMembers } from "../lib/orgMembers";

export default function UsersPage() {
  const orgsQuery = useManageableOrgs();
  const [orgId, setOrgId] = useState<number | null>(null);

  useEffect(() => {
    if (orgId === null && orgsQuery.data && orgsQuery.data.length) {
      setOrgId(orgsQuery.data[0].id);
    }
  }, [orgId, orgsQuery.data]);

  if (orgsQuery.isError) {
    return <PageErrorState error={orgsQuery.error} fallbackTitle="Failed to load organizations" />;
  }
  if (!orgsQuery.isLoading && (!orgsQuery.data || !orgsQuery.data.length)) {
    return (
      <div className="rounded-2xl border border-night-500 bg-night-700 p-6 text-sm text-slate-300">
        You do not manage any organizations.
      </div>
    );
  }

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <div className="text-xs uppercase tracking-[0.2em] text-slate-400">User Management</div>
          <h1 className="mt-2 flex items-center gap-2 text-2xl font-semibold text-white">
            <span className="text-brand-200">{ObjectIcons.users}</span>
            Users
          </h1>
          <p className="mt-1 text-xs text-slate-400">Invite members, assign roles and per-project access.</p>
        </div>
        {orgsQuery.data && orgsQuery.data.length > 1 ? (
          <div className="w-64">
            <SelectField
              label="Organization"
              value={orgId ? String(orgId) : ""}
              onChange={(value) => setOrgId(value ? Number(value) : null)}
              options={orgsQuery.data.map((org) => ({ value: String(org.id), label: org.name }))}
              searchable
              searchPlaceholder="Search organizations…"
            />
          </div>
        ) : null}
      </div>

      {orgId ? <PermissionGate action="org_manage" decision={orgsQuery.data?.some((org) => org.id === orgId) ?? false}>
        <ConfigProvider theme={{ algorithm: theme.darkAlgorithm, token: { colorPrimary: "#4dd4ff", colorBgContainer: "#101c30", borderRadius: 10, controlHeight: 40 } }}>
          <OrgUsers key={orgId} orgId={orgId} />
        </ConfigProvider>
      </PermissionGate> : null}
    </div>
  );
}

function OrgUsers({ orgId }: { orgId: number }) {
  const [tab, setTab] = useState("members");
  const [role, setRole] = useState("all");
  const [query, setQuery] = useState("");
  const toast = useToast();
  const membersQuery = useOrgMembers(tab === "members" ? orgId : undefined);
  const roleLabels = Array.from(new Set(membersQuery.data?.map((member) => member.role_name))).sort();
  const [accessMember, setAccessMember] = useState<OrgMember | null>(null);

  if (membersQuery.isError) {
    return <PageErrorState error={membersQuery.error} fallbackTitle="Failed to load members" />;
  }

  const members = (membersQuery.data ?? []).filter((member) =>
    (role === "all" || member.role_name === role) &&
    [member.email, member.username, member.first_name, member.last_name].join(" ").toLowerCase().includes(query.trim().toLowerCase()));
  const activeMember = accessMember
    ? membersQuery.data?.find((m) => m.user_id === accessMember.user_id)
    : null;

  return (
    <div className="space-y-4">
      <Tabs activeKey={tab} onChange={setTab} items={[
        { key: "members", label: "Members", icon: <TeamOutlined aria-hidden /> },
        { key: "invitations", label: "Invitations", icon: <MailOutlined aria-hidden /> },
      ]} tabBarExtraContent={<AddUserDialog orgId={orgId} onSuccess={(message) => toast.push(message, "success")} />} />
      {tab === "invitations" ? <Invitations orgId={orgId} /> : (
      <section className="aist-card border-night-500/80 p-0">
        <div className="flex flex-wrap items-center justify-between gap-3 p-4">
          <Input placeholder="Search by name or email" aria-label="Search members" value={query} style={{ maxWidth: 280 }}
            prefix={<SearchOutlined />} onChange={(event) => setQuery(event.target.value)} allowClear />
          <div className="w-44">
            <SelectField label="Filter roles" hideLabel value={role} onChange={setRole}
              options={[{ value: "all", label: "All roles" }, ...roleLabels.map((name) => ({ value: name, label: name }))]} />
          </div>
        </div>
        <div className="overflow-x-auto">
          <table className="w-full min-w-[780px] table-fixed text-left text-sm [&_td]:px-5 [&_td]:py-4 [&_th]:px-5 [&_th]:py-3 [&_th]:text-left">
            <thead className="bg-night-600 text-xs uppercase tracking-wide text-slate-400">
              <tr><th className="w-[32%]">Member</th><th className="w-[22%]">Role</th><th>API tokens</th><th>Status</th><th className="w-48">Action</th></tr>
            </thead>
            <tbody>
              {members.map((member) => <MemberRow key={member.user_id} member={member} onManageAccess={() => setAccessMember(member)} />)}
              {!members.length && <tr><td colSpan={5}>{membersQuery.isLoading ? "Loading members…" : "No matching members."}</td></tr>}
            </tbody>
          </table>
        </div>
        <p className="border-t border-night-500 px-5 py-3 text-xs text-slate-400">Results ({members.length})</p>
      </section>)}

      {activeMember ? (
        <AccessDrawer orgId={orgId} member={activeMember} onClose={() => setAccessMember(null)} />
      ) : null}
    </div>
  );
}

function MemberRow({ member, onManageAccess }: { member: OrgMember; onManageAccess: () => void }) {
  const name = getDisplayName(member);
  return (
    <tr className="border-t border-night-500">
      <td>
        <div className="flex items-center gap-3">
          <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-full bg-night-600 text-brand-500" aria-hidden>
            {name.slice(0, 1).toUpperCase()}
          </span>
          <div className="min-w-0">
            <div className="truncate font-medium" title={name}>{name}</div>
            <div className="truncate text-xs text-slate-400" title={member.email}>{member.email}</div>
          </div>
        </div>
      </td>
      <td><span className={`inline-flex items-center gap-1 rounded-full border px-2 py-1 text-xs ${getRoleBadgeClass(member.role_name)}`}>
        {getRoleIcon(member.role_name)}
        {member.role_name}
      </span></td>
      <td>{member.token_count ? `${member.token_count} active` : "—"}</td>
      <td className={member.is_active ? "text-emerald-300" : "text-slate-400"}>{member.is_active ? "Active" : "Disabled"}</td>
      <td><button className="aist-icon-button" onClick={onManageAccess}><SettingOutlined aria-hidden /> Manage access</button></td>
    </tr>
  );
}

function AccessDrawer({
  orgId,
  member,
  onClose,
}: {
  orgId: number;
  member: OrgMember;
  onClose: () => void;
}) {
  const { apply, feedback } = useAccessFeedback();
  return (
    <Drawer open title={getDisplayName(member)} onClose={onClose} width={540} zIndex={50}>
      {feedback}
      <MemberAccess apply={apply} orgId={orgId} member={member} />
    </Drawer>
  );
}

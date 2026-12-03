import { useEffect, useMemo, useState } from "react";
import { Alert, Button, Popconfirm, Space, Spin, Tag } from "antd";
import { ApartmentOutlined, DeleteOutlined, ReloadOutlined, SafetyCertificateOutlined, UserAddOutlined } from "@ant-design/icons";

import ProjectAccessEditor from "../../components/ProjectAccessEditor";
import SelectField from "../../components/SelectField";
import { toUserMessage } from "../../lib/api";
import {
  ROLE_OPTIONS, buildRoleByProject, type RoleByProject,
  useChangeMemberRole, useGrantProject, useInviteMember, useOrgMembers,
  useRemoveMember, useResetOrgMemberAccess, useRevokeProject,
} from "../../lib/orgMembers";
import { useManageableOrgs, useProjects } from "../../lib/queries";

export type AccessTarget = {
  id: number;
  email: string;
  username: string;
  isActive: boolean;
  isSuperuser: boolean;
  organizationId: number | null;
};

const roleOptions = ROLE_OPTIONS.map((role) => ({ value: String(role.id), label: role.name }));

export default function UserAccessPanel({ target }: { target: AccessTarget }) {
  const organizations = useManageableOrgs();
  const [orgId, setOrgId] = useState<number | null>(target.organizationId);
  useEffect(() => {
    if (organizations.data?.length && !organizations.data.some((org) => org.id === orgId)) {
      setOrgId(organizations.data[0].id);
    }
  }, [organizations.data, orgId]);

  return (
    <section className="aist-user-access" aria-labelledby="aist-user-access-heading">
      <h3 id="aist-user-access-heading"><SafetyCertificateOutlined aria-hidden /> AIST access</h3>
      <p className="aist-access-muted">Manage organization roles and project access. Changes here apply immediately.</p>
      {target.isSuperuser ? <Alert showIcon type="info" message="This user is a platform administrator. Organization roles do not limit their access; the superuser setting is managed in the account form above." /> : null}
      {organizations.isError ? <Alert showIcon type="error" message={toUserMessage(organizations.error)} /> : null}
      {organizations.isLoading ? <Spin aria-label="Loading organizations" /> : null}
      {organizations.data?.length ? (
        <div className="aist-access-organization">
          <ApartmentOutlined aria-hidden />
          <SelectField appearance="admin" label="Organization" value={orgId ? String(orgId) : ""}
            options={organizations.data.map((org) => ({ value: String(org.id), label: org.name }))}
            onChange={(value) => setOrgId(Number(value))} searchable />
        </div>
      ) : !organizations.isLoading && !organizations.isError ? <Alert showIcon message="Create an organization before assigning access." /> : null}
      {orgId ? <OrganizationAccess key={orgId} orgId={orgId} target={target} /> : null}
    </section>
  );
}

function OrganizationAccess({ orgId, target }: { orgId: number; target: AccessTarget }) {
  const members = useOrgMembers(orgId);
  const projects = useProjects();
  const changeRole = useChangeMemberRole(orgId);
  const grant = useGrantProject(orgId);
  const revoke = useRevokeProject(orgId);
  const reset = useResetOrgMemberAccess(orgId);
  const remove = useRemoveMember(orgId);
  const invite = useInviteMember(orgId);
  const [feedback, setFeedback] = useState<{ type: "success" | "error"; message: string } | null>(null);
  const [newRole, setNewRole] = useState(String(ROLE_OPTIONS[0].id));
  const [scope, setScope] = useState("full");
  const [draftGrants, setDraftGrants] = useState<RoleByProject>({});
  const member = members.data?.find((item) => item.user_id === target.id);
  const orgProjects = useMemo(() => (projects.data ?? [])
    .filter((project) => project.organizationId === orgId)
    .map((project) => ({ id: project.id, name: project.name })), [projects.data, orgId]);
  const busy = changeRole.isPending || grant.isPending || revoke.isPending || reset.isPending || remove.isPending || invite.isPending;

  async function apply(operation: () => Promise<unknown>, message: string) {
    setFeedback(null);
    try {
      await operation();
      setFeedback({ type: "success", message });
      return true;
    } catch (error) {
      setFeedback({ type: "error", message: toUserMessage(error) });
      return false;
    }
  }

  if (members.isLoading || projects.isLoading) return <Spin aria-label="Loading access" />;
  if (members.isError || projects.isError) return <Alert showIcon type="error" message={toUserMessage(members.error || projects.error)} />;

  return (
    <div className="aist-access-body">
      {feedback ? <Alert showIcon type={feedback.type} message={feedback.message} role={feedback.type === "error" ? "alert" : "status"} /> : null}
      {member ? (
        <>
          <div className="aist-access-toolbar">
            {member.membership_type === "full" ? (
              <SelectField appearance="admin" label="Organization role" value={String(member.role_id ?? "")}
                options={roleOptions} disabled={busy}
                onChange={(value) => apply(() => changeRole.mutateAsync({ userId: target.id, roleId: Number(value) }), "Organization role updated.")} />
            ) : <Tag icon={<SafetyCertificateOutlined aria-hidden />}>Selected projects only</Tag>}
            <Space wrap>
              <Popconfirm title="Restore full organization access?" description="This clears individual project restrictions." okText="Restore access"
                onConfirm={async () => { await apply(() => reset.mutateAsync(target.id), "Full organization access restored."); }}>
                <Button icon={<ReloadOutlined aria-hidden />} disabled={busy}>Restore full access</Button>
              </Popconfirm>
              <Popconfirm title="Remove this organization membership?" description="Access and API tokens for this organization will be revoked." okText="Remove membership"
                onConfirm={async () => { await apply(() => remove.mutateAsync(target.id), "Organization membership removed."); }}>
                <Button danger icon={<DeleteOutlined aria-hidden />} disabled={busy}>Remove membership</Button>
              </Popconfirm>
            </Space>
          </div>
          <p className="aist-access-muted">{member.membership_type === "full"
            ? "Each project inherits the organization role. You can reduce a project's role or select No access."
            : "Only the projects granted below are accessible. No access means the project is unavailable."}</p>
          <ProjectAccessEditor appearance="admin" projects={orgProjects} roleByProject={buildRoleByProject(member, orgProjects)}
            maxRoleId={member.membership_type === "full" ? member.role_id : null} disabled={busy}
            onSetRole={(projectId, roleId) => apply(() => roleId === null
              ? revoke.mutateAsync({ userId: target.id, projectId })
              : grant.mutateAsync({ userId: target.id, projectId, roleId }), "Project access updated.")} />
        </>
      ) : (
        <>
          <Alert showIcon message="This user is not a member of this organization." />
          {!target.isActive ? <Alert showIcon type="warning" message="Activate and save this account before adding a membership." /> : null}
          <div className="aist-access-toolbar">
            <SelectField appearance="admin" label="Access scope" value={scope} onChange={setScope} disabled={busy}
              options={[{ value: "full", label: "Organization member" }, { value: "restricted", label: "Selected projects only" }]} />
            {scope === "full" ? <SelectField appearance="admin" label="Organization role" value={newRole} onChange={setNewRole} options={roleOptions} disabled={busy} /> : null}
          </div>
          {scope === "restricted" ? <ProjectAccessEditor appearance="admin" projects={orgProjects} roleByProject={draftGrants} disabled={busy}
            onSetRole={(id, role) => setDraftGrants((current) => ({ ...current, [id]: role }))} /> : null}
          <Button type="primary" icon={<UserAddOutlined aria-hidden />} loading={invite.isPending} disabled={busy || !target.isActive || !target.email}
            onClick={() => apply(() => invite.mutateAsync(scope === "full"
              ? { email: target.email, role_id: Number(newRole) }
              : { email: target.email, project_grants: Object.entries(draftGrants)
                .filter(([, role]) => role !== null).map(([id, role]) => ({ project_id: Number(id), role_id: role as number })) }), "Organization membership added.")}>
            Add membership
          </Button>
        </>
      )}
    </div>
  );
}

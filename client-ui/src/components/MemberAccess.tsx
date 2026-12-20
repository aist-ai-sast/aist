import { useState } from "react";
import { Alert, Button, Popconfirm, Space, Spin, Tag } from "antd";
import { DeleteOutlined, KeyOutlined, ReloadOutlined, SafetyCertificateOutlined } from "@ant-design/icons";

import { toUserMessage } from "../lib/api";
import { assignmentOptions, useMembershipOptions, type OrgMember, useChangeMemberRole, useGrantProject,
  useRemoveMember, useResetMemberPassword, useResetOrgMemberAccess, useRevokeProject } from "../lib/orgMembers";
import ProjectAccessEditor from "./ProjectAccessEditor";
import SelectField from "./SelectField";

export function useAccessFeedback() {
  const [feedback, setFeedback] = useState<{ type: "success" | "error"; message: string } | null>(null);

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

  return {
    apply,
    feedback: feedback ? <Alert showIcon type={feedback.type} message={feedback.message} role={feedback.type === "error" ? "alert" : "status"} /> : null,
  };
}

export default function MemberAccess({ orgId, member, admin = false, apply }: {
  apply: ReturnType<typeof useAccessFeedback>["apply"];
  orgId: number; member: OrgMember; admin?: boolean;
}) {
  const appearance = admin ? "admin" : "portal";
  const options = useMembershipOptions(orgId, member.user_id);
  const changeRole = useChangeMemberRole(orgId);
  const grant = useGrantProject(orgId);
  const revoke = useRevokeProject(orgId);
  const reset = useResetOrgMemberAccess(orgId);
  const remove = useRemoveMember(orgId);
  const password = useResetMemberPassword(orgId);
  const busy = changeRole.isPending || grant.isPending || revoke.isPending || reset.isPending || remove.isPending || password.isPending;

  if (options.isLoading) return <Spin aria-label="Loading access" />;
  if (!options.data || options.isError) return <Alert showIcon type="error" message={toUserMessage(options.error)} />;
  return (
    <div className={admin ? "aist-access-body" : "space-y-4"}>
      <div className={admin ? "aist-access-toolbar" : "flex flex-wrap items-end gap-3"}>
        {member.membership_type === "full" ? (
          <SelectField appearance={appearance} label="Organization role" value={String(member.role_id ?? "")}
            options={assignmentOptions(options.data.roles, [options.data])} disabled={busy || !member.allowed_actions.includes("change_role")}
            onChange={(value) => apply(() => changeRole.mutateAsync({ userId: member.user_id, roleId: Number(value) }), "Organization role updated.")} />
        ) : <Tag icon={<SafetyCertificateOutlined aria-hidden />}>{member.role_name}</Tag>}
        <Space wrap>
          {!admin && member.allowed_actions.includes("reset_password") && <Button icon={<KeyOutlined aria-hidden />} disabled={busy}
            onClick={() => apply(() => password.mutateAsync(member.user_id),
              `Password reset email sent to ${member.email}. They can use the link to choose a new password.`)}>Reset password</Button>}
          {member.allowed_actions.includes("reset_access") && <Popconfirm title="Restore full organization access?" description="This clears individual project restrictions." okText="Restore access"
            onConfirm={async () => { await apply(() => reset.mutateAsync(member.user_id), "Full organization access restored."); }}>
            <Button icon={<ReloadOutlined aria-hidden />} disabled={busy}>Reset to full access</Button>
          </Popconfirm>}
          {member.allowed_actions.includes("remove") && <Popconfirm title="Remove this organization membership?" description="Access and API tokens for this organization will be revoked." okText="Remove membership"
            onConfirm={async () => { await apply(() => remove.mutateAsync(member.user_id), "Organization membership removed."); }}>
            <Button danger icon={<DeleteOutlined aria-hidden />} disabled={busy}>Remove membership</Button>
          </Popconfirm>}
        </Space>
      </div>
      <p className={admin ? "aist-access-muted" : "text-sm text-slate-400"}>{member.membership_type === "full"
        ? "Each project inherits the organization role. You can reduce a project's role or select No access."
        : "Only the projects granted below are accessible. No access means the project is unavailable."}</p>
      <ProjectAccessEditor appearance={appearance} projects={options.data.projects} roles={options.data.roles}
        roleByProject={{}} disabled={busy}
        onSetRole={(projectId, roleId) => apply(() => roleId === null
          ? revoke.mutateAsync({ userId: member.user_id, projectId })
          : grant.mutateAsync({ userId: member.user_id, projectId, roleId }), "Project access updated.")} />
    </div>
  );
}

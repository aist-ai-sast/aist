import { useState, type Dispatch, type SetStateAction } from "react";
import { Alert, Button, Input, Modal, Space, Spin, Typography } from "antd";
import { CheckOutlined, MailOutlined, SafetyCertificateOutlined, UserAddOutlined } from "@ant-design/icons";

import ProjectAccessEditor from "./ProjectAccessEditor";
import SelectField from "./SelectField";
import { toUserMessage } from "../lib/api";
import { assignmentOptions, inviteResultMessage, useMembershipOptions, type MembershipOptions, useAddUser, type RoleByProject } from "../lib/orgMembers";
import { useManageableOrgs } from "../lib/queries";
import { getRoleIcon } from "../lib/roleBadge";

type Draft = { scope: "full" | "restricted" | "keep"; role: string; grants: RoleByProject };
export const initialAccess: Draft = { scope: "full", role: "", grants: {} };

export function accessPayload(draft: Draft, options?: MembershipOptions) {
  if (draft.scope === "full") return { role_id: draft.role ? Number(draft.role) : options?.default_role_id };
  if (draft.scope === "restricted") return {
    project_grants: Object.entries(draft.grants).flatMap(([id, role]) =>
      role === null ? [] : [{ project_id: Number(id), role_id: role }]),
  };
  return {};
}

export function AccessFields({ options, draft, setDraft, disabled, admin = false, keep = false }: {
  options: ReturnType<typeof useMembershipOptions>; draft: Draft; setDraft: Dispatch<SetStateAction<Draft>>; disabled: boolean; admin?: boolean; keep?: boolean;
}) {
  if (options.isLoading) return <Spin aria-label="Loading access" />;
  if (!options.data || options.isError) return <Alert type="error" message={toUserMessage(options.error)} showIcon />;
  const appearance = admin ? "admin" : "portal";
  const access = accessPayload(draft, options.data);
  const role = options.data.roles.find((item) => item.id === access.role_id);
  const selected = access.project_grants?.length ?? 0;
  return <>
    <SelectField appearance={appearance} label="Access scope" value={draft.scope} disabled={disabled}
      onChange={(scope) => setDraft({ ...draft, scope: scope as Draft["scope"] })}
      options={[{ value: "full", label: "Organization member" }, { value: "restricted", label: "Selected projects only" },
        ...(keep ? [{ value: "keep", label: "Keep existing permissions" }] : [])]} />
    {draft.scope === "full" && <>
      <SelectField appearance={appearance} label="Organization role" value={String(access.role_id)} disabled={disabled}
        options={assignmentOptions(options.data.roles, [options.data])}
        onChange={(value) => setDraft({ ...draft, role: value })} />
      <Space>{getRoleIcon(role?.name ?? "")} {role?.name} across all projects in this organization</Space>
    </>}
    {draft.scope === "restricted" && <>
      <ProjectAccessEditor roles={options.data.roles} appearance={appearance} disabled={disabled} roleByProject={draft.grants}
          projects={options.data.projects}
          onSetRole={(id, value) => setDraft((current) => ({ ...current, grants: { ...current.grants, [id]: value } }))} />
      <Typography.Text>{selected ? `Selected projects (${selected})` : "Choose at least one project role."}</Typography.Text>
    </>}
  </>;
}

type Options = {
  orgId?: number;
  inviteUrl?: string;
  directoryUrl?: string;
  onClose?: (message?: string) => void;
};

function useInitialAccess(orgId?: number | null) {
  const [organization, setOrganization] = useState(orgId ? String(orgId) : "");
  const [draft, setDraft] = useState(initialAccess);
  const options = useMembershipOptions(Number(organization));
  return { organization, setOrganization, draft, setDraft, options, access: accessPayload(draft, options.data) };
}

function OrganizationFields({ selection, disabled, admin, existing }: {
  selection: ReturnType<typeof useInitialAccess>; disabled: boolean; admin: boolean; existing?: boolean;
}) {
  const organizations = useManageableOrgs();
  const { organization, setOrganization, draft, setDraft } = selection;
  return <>
        {admin && <SelectField appearance="admin" label="Organization" searchable disabled={disabled}
          value={organization} options={(organizations.data ?? []).map((org) => ({ value: String(org.id), label: org.name }))}
          onChange={(value) => { setOrganization(value); setDraft(initialAccess); }} />}
        {organizations.isError && <Alert type="error" message={toUserMessage(organizations.error)} />}
        {organization && <AccessFields admin={admin} options={selection.options} draft={draft}
          setDraft={setDraft} disabled={disabled} keep={existing} />}
  </>;
}

export function GoogleApprovalFields({ orgId, existing }: { orgId: number | null; existing: boolean }) {
  const selection = useInitialAccess(orgId);
  const { organization, draft, access } = selection;
  return <div className="aist-access-body">
    <OrganizationFields selection={selection} admin disabled={false} existing={existing} />
    <input type="hidden" name="organization" value={organization} />
    <input type="hidden" name="access" value={draft.scope} />
    <input type="hidden" name="role_id" value={access.role_id ?? ""} />
    <input type="hidden" name="project_grants" value={JSON.stringify(access.project_grants ?? [])} />
    {existing && <label><input name="link_existing" type="checkbox" /> Link this Google identity, disable password sign-in and end existing sessions</label>}
  </div>;
}

const accountTypes = {
  member: { value: "member", label: "Organization member" },
  platform: { value: "platform", label: "Superuser" },
} as const;

export function AddUser({ orgId, inviteUrl, directoryUrl, onClose }: Options) {
  const admin = !!inviteUrl;
  const selection = useInitialAccess(orgId);
  const { organization, access } = selection;
  const [platform, setPlatform] = useState(false);
  const [email, setEmail] = useState("");
  const [message, setMessage] = useState("");
  const add = useAddUser(Number(organization), platform ? inviteUrl : undefined);
  const disabled = add.isPending || (!platform && (!organization || !selection.options.isSuccess || access.project_grants?.length === 0));
  const fields = <>
    {admin && <SelectField appearance="admin" label="Account type"
      options={Object.values(accountTypes)} disabled={add.isPending}
      value={platform ? accountTypes.platform.value : accountTypes.member.value}
      onChange={(value) => setPlatform(value === accountTypes.platform.value)} />}
    <label className={admin ? undefined : "grid gap-2 text-xs text-slate-400"}>Email
      <Input type="email" required maxLength={254} prefix={<MailOutlined />} placeholder="name@company.com"
        value={email} disabled={add.isPending} onChange={(event) => setEmail(event.target.value)} />
    </label>
    {platform ? <Alert type="warning" showIcon icon={<SafetyCertificateOutlined />}
      message="Full platform access" description="Superusers manage all organizations and platform settings. Google sign-in uses the platform client." /> :
      <OrganizationFields selection={selection} disabled={add.isPending} admin={admin} />}
  </>;
  return <form style={{ display: "grid", gap: 16, minWidth: 0, maxWidth: 720 }} onSubmit={async (event) => {
    event.preventDefault();
    if (disabled) return;
    setMessage("");
    try {
      const result = await add.mutateAsync({ email: email.trim(), ...(platform ? {} : access) });
      const feedback = inviteResultMessage(result);
      setEmail("");
      setMessage(feedback);
      onClose?.(feedback);
    } catch { /* React Query exposes the server error below. */ }
  }}>
    <Alert showIcon type="info" message="New users receive an invitation. Existing users get access immediately without an email." />
    {fields}
    {add.isError && <Alert showIcon type="error" role="alert" message={toUserMessage(add.error)} />}
    {message && <Alert showIcon type="success" icon={<CheckOutlined />} role="status" message={message} />}
    <Space wrap>
      <Button type="primary" aria-label="Add user" icon={<UserAddOutlined aria-hidden />} htmlType="submit" loading={add.isPending} disabled={disabled}>Add user</Button>
      <Button disabled={add.isPending} href={directoryUrl} onClick={() => onClose?.()}>Cancel</Button>
    </Space>
  </form>;
}


export function AddUserDialog({ orgId, inviteUrl, onSuccess }: Pick<Options, "orgId" | "inviteUrl"> & {
  onSuccess?: (message: string) => void;
}) {
  const [open, setOpen] = useState(false);
  const [notice, setNotice] = useState("");
  return <>
    {notice && <Alert type="success" role="status" message={notice} showIcon closable onClose={() => setNotice("")} />}
    {!open && <button className={inviteUrl ? "btn btn-primary" : "aist-icon-button"} type="button"
      onClick={() => { setNotice(""); setOpen(true); }}>
      <UserAddOutlined aria-hidden /> Add user
    </button>}
    {open && <Modal open centered title={<><UserAddOutlined aria-hidden /> Add user</>}
      zIndex={inviteUrl ? 1050 : undefined} footer={null} onCancel={() => setOpen(false)}>
      <AddUser orgId={orgId} inviteUrl={inviteUrl} onClose={(message) => {
        if (message) (onSuccess ?? setNotice)(message);
        setOpen(false);
      }} />
    </Modal>}
  </>;
}

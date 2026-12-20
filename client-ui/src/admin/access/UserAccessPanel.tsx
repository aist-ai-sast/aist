import { useEffect, useState } from "react";
import { Alert, Button, Spin } from "antd";
import { ApartmentOutlined, SafetyCertificateOutlined, UserAddOutlined } from "@ant-design/icons";

import { AccessFields, accessPayload, initialAccess } from "../../components/InitialAccess";
import MemberAccess, { useAccessFeedback } from "../../components/MemberAccess";
import SelectField from "../../components/SelectField";
import { toUserMessage } from "../../lib/api";
import { useAssignMember, useMembershipOptions, useOrgMembers } from "../../lib/orgMembers";
import { useManageableOrgs } from "../../lib/queries";

export type AccessTarget = {
  id: number;
  email: string;
  username: string;
  isActive: boolean;
  isSuperuser: boolean;
  organizationId: number | null;
};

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
  const assign = useAssignMember(orgId, target.id);
  const { feedback, apply } = useAccessFeedback();
  const [draft, setDraft] = useState(initialAccess);
  const member = members.data?.find((item) => item.user_id === target.id);
  const options = useMembershipOptions(!member && members.isSuccess ? orgId : 0);
  const access = accessPayload(draft, options.data);
  const busy = assign.isPending;

  if (members.isLoading) return <Spin aria-label="Loading access" />;
  if (members.isError) return <Alert showIcon type="error" message={toUserMessage(members.error)} />;
  return (
    <div className="aist-access-body">
      {feedback}
      {member ? (
        <MemberAccess member={member} orgId={orgId} admin apply={apply} />
      ) : (
        <>
          <Alert showIcon message="This user is not a member of this organization." />
          {!target.isActive ? <Alert showIcon type="warning" message="Activate and save this account before adding a membership." /> : null}
          <AccessFields admin options={options} draft={draft} setDraft={setDraft} disabled={busy} />
          <Button type="primary" icon={<UserAddOutlined aria-hidden />} loading={assign.isPending}
            disabled={busy || !target.isActive || !options.isSuccess || access.project_grants?.length === 0}
            onClick={() => apply(() => assign.mutateAsync(access), "Organization membership added.")}>
            Add membership
          </Button>
        </>
      )}
    </div>
  );
}

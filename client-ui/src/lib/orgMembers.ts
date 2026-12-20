import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { fetchJson } from "./api";
import { getRoute } from "./routes";

export type MembershipType = "full" | "restricted";

export type RoleOption = { id: number; name: string };
export type RoleChoices = { role_ids: number[] };
export type ProjectOption = RoleChoices & {
  id: number;
  name: string;
  role_id: number | null;
  allowed_actions: "project_operate"[];
};
export type MembershipOptions = RoleChoices & {
  roles: RoleOption[];
  default_role_id: number;
  projects: ProjectOption[];
};

export type OrgMember = {
  user_id: number;
  username: string;
  email: string;
  first_name: string;
  last_name: string;
  is_active: boolean;
  allowed_actions: ("change_role" | "remove" | "reset_access" | "reset_password")[];
  role_id: number | null;
  role_name: string;
  membership_type: MembershipType;
  has_token: boolean;
  token_count: number;
};

export type RoleByProject = Record<number, number | null>;

export function assignmentOptions(roles: RoleOption[], targets: RoleChoices[]) {
  return roles.map(({ id, name }) => ({
    value: String(id), label: name, disabled: !targets.length || targets.some((target) => !target.role_ids.includes(id)),
  }));
}

export type InvitePayload = {
  email: string;
  first_name?: string;
  last_name?: string;
  role_id?: number;
  project_grants?: { project_id: number; role_id: number }[];
};

export type InviteResult =
  | { outcome: "invited"; invitation_id: number; email: string }
  | { outcome: "added"; user_id: number; email: string };

const membersKey = (orgId: number) => ["org-members", orgId];

export function useOrgMembers(orgId?: number) {
  return useQuery({
    queryKey: membersKey(orgId ?? 0),
    enabled: !!orgId,
    staleTime: 0,
    refetchOnWindowFocus: true,
    queryFn: () => fetchJson<OrgMember[]>(getRoute("org_members_url", { org_id: orgId! })),
  });
}

export function useMembershipOptions(orgId: number, userId?: number) {
  return useQuery({
    queryKey: [...membersKey(orgId), "options", userId],
    enabled: orgId > 0,
    staleTime: 0,
    refetchOnWindowFocus: true,
    queryFn: () => {
      const url = getRoute("org_member_options_url", { org_id: orgId });
      return fetchJson<MembershipOptions>(userId === undefined ? url : url + "?user_id=" + userId);
    },
  });
}

function useMembersMutation<TVars, TResult = unknown>(
  orgId: number,
  mutationFn: (vars: TVars) => Promise<TResult>,
) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn,
    onSuccess: () => queryClient.invalidateQueries({ queryKey: membersKey(orgId) }),
  });
}

export function useAddUser(orgId: number, platformUrl?: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (payload: InvitePayload) => fetchJson<InviteResult>(platformUrl || getRoute("org_members_url", { org_id: orgId }), {
      method: "POST",
      body: JSON.stringify(payload),
    }),
    onSuccess: (result) => queryClient.invalidateQueries({
      queryKey: result.outcome === "added" ? membersKey(orgId) : ["invitations"],
    }),
  });
}

export function useAssignMember(orgId: number, userId: number) {
  return useMembersMutation<Omit<InvitePayload, "email">>(orgId, (payload) =>
    fetchJson(getRoute("org_member_detail_url", { org_id: orgId, user_id: userId }), {
      method: "POST", body: JSON.stringify(payload),
    }),
  );
}

export function inviteResultMessage(result: InviteResult): string {
  return result.outcome === "added"
    ? `${result.email} already has an account. Access granted immediately. No email was sent.`
    : `Invitation created for ${result.email}. Check delivery in Invitations.`;
}

export function useChangeMemberRole(orgId: number) {
  return useMembersMutation<{ userId: number; roleId: number }>(orgId, ({ userId, roleId }) =>
    fetchJson(getRoute("org_member_detail_url", { org_id: orgId, user_id: userId }), {
      method: "PATCH",
      body: JSON.stringify({ role_id: roleId }),
    }),
  );
}

export function useRemoveMember(orgId: number) {
  return useMembersMutation<number>(orgId, (userId) =>
    fetchJson(getRoute("org_member_detail_url", { org_id: orgId, user_id: userId }), { method: "DELETE" }),
  );
}

export function useResetMemberPassword(orgId: number) {
  return useMembersMutation<number>(orgId, (userId) =>
    fetchJson(getRoute("org_member_reset_password_url", { org_id: orgId, user_id: userId }), { method: "POST" }),
  );
}

// The only path back to full access for a restricted member — narrowing
// happens implicitly via grant/revoke, but broadening always requires this
// explicit, deliberate action (never a side effect of an emptied grant list).
export function useResetOrgMemberAccess(orgId: number) {
  return useMembersMutation<number>(orgId, (userId) =>
    fetchJson(getRoute("org_member_reset_access_url", { org_id: orgId, user_id: userId }), { method: "POST" }),
  );
}

export function useGrantProject(orgId: number) {
  return useMembersMutation<{ userId: number; projectId: number; roleId: number }>(
    orgId,
    ({ userId, projectId, roleId }) =>
      fetchJson(getRoute("org_member_project_grants_url", { org_id: orgId, user_id: userId }), {
        method: "POST",
        body: JSON.stringify({ project_id: projectId, role_id: roleId }),
      }),
  );
}

export function useRevokeProject(orgId: number) {
  return useMembersMutation<{ userId: number; projectId: number }>(orgId, ({ userId, projectId }) =>
    fetchJson(
      getRoute("org_member_project_grant_detail_url", {
        org_id: orgId,
        user_id: userId,
        project_id: projectId,
      }),
      { method: "DELETE" },
    ),
  );
}

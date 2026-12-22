import { useAuthStatus, type UserProfile } from "./auth";
import type { IntegrationType } from "./integrationTypes";

export function organizationActions(profile: UserProfile | null | undefined, organizationId: number | null) {
  return profile?.organization_memberships?.find((item) => item.organization_id === organizationId)?.allowed_actions ?? [];
}

export function usePermissions(organizationId?: number) {
  const auth = useAuthStatus();
  const actions = organizationId === undefined
    ? auth.data?.allowed_actions ?? []
    : organizationActions(auth.data, organizationId);
  return { actions, isLoading: auth.isLoading };
}

/** Integration types the server lets this account create, change or override. */
export function useManageableIntegrationTypes(): readonly IntegrationType[] {
  return useAuthStatus().data?.manageable_integration_types ?? [];
}

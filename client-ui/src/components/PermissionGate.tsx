import type { ReactNode } from "react";

import type { ProjectAction } from "../types";
import { usePermissions } from "../lib/permissions";

type PermissionGateProps = {
  action: "org_manage" | ProjectAction;
  projectActions?: ProjectAction[];
  fallback?: ReactNode;
  loadingFallback?: ReactNode;
  children: ReactNode;
  organizationId?: number;
  /** Decision for a server-rendered action or a selection of resources. */
  decision?: boolean;
};

function ProfilePermissionGate({
  fallback = null,
  loadingFallback = null,
  children,
  organizationId,
}: PermissionGateProps) {
  const perms = usePermissions(organizationId);
  if (perms.isLoading) return <>{loadingFallback}</>;
  return perms.actions.includes("org_manage") ? <>{children}</> : <>{fallback}</>;
}

export default function PermissionGate(props: PermissionGateProps) {
  if (props.decision !== undefined) return <>{props.decision ? props.children : props.fallback ?? null}</>;
  if (props.action === "org_manage") return <ProfilePermissionGate {...props} />;
  return <>{props.projectActions?.includes(props.action) ? props.children : props.fallback ?? null}</>;
}

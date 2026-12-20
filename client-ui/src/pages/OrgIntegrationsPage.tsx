import { useManageableOrgs } from "../lib/queries";
import OrgIntegrationsSection from "../components/OrgIntegrationsSection";
import WorkItemProvidersSection from "../components/WorkItemProvidersSection";
import ProjectOverridesSection from "../components/ProjectOverridesSection";

export default function OrgIntegrationsPage() {
  const manageableOrgsQuery = useManageableOrgs();

  const requested = Number(new URLSearchParams(window.location.search).get("organization"));
  const orgs = (manageableOrgsQuery.data ?? []).filter((org) => !requested || org.id === requested);

  if (manageableOrgsQuery.isLoading) {
    return (
      <div className="rounded-2xl border border-night-500 bg-night-700 p-6 text-sm text-slate-300">
        Loading...
      </div>
    );
  }

  if (orgs.length === 0) {
    return (
      <div className="rounded-2xl border border-night-500 bg-night-700 p-6 text-sm text-slate-400">
        You need Maintainer or Owner role in an organization to manage integrations.
      </div>
    );
  }

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-semibold text-white">Integrations</h1>
        <p className="mt-1 text-xs text-slate-400">
          Manage org-level credentials for source control, notifications, and issue trackers.
        </p>
      </div>

      {orgs.map((org) => (
        <div key={org.id} className="space-y-4">
          {requested > 0 && <a className="text-brand-500" href={`/aist-admin/user/organization-sign-in/${org.id}/`}>Back to sign-in policy</a>}
          {(orgs.length > 1 || requested > 0) && (
            <div className="text-xs uppercase tracking-[0.2em] text-slate-400 pt-2">
              {org.name}
            </div>
          )}
          <OrgIntegrationsSection orgId={org.id} />
          <WorkItemProvidersSection orgId={org.id} />
          <ProjectOverridesSection orgId={org.id} />
        </div>
      ))}
    </div>
  );
}

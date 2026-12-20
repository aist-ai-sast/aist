import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createRoot } from "react-dom/client";

import { AddUser, AddUserDialog, GoogleApprovalFields } from "../../components/InitialAccess";
import Invitations from "../../components/Invitations";
import { AdminTheme } from "../shared/AdminTheme";
import UserAccessPanel, { type AccessTarget } from "./UserAccessPanel";
import "./style.css";

const container = document.getElementById("aist-user-access-root");
const bootstrap = document.getElementById("aist-user-access-data");
if (container && bootstrap) {
  type Editor = { mode: "access"; target: AccessTarget }
    | { mode: "review"; existing: boolean; organizationId: number | null }
    | { mode: "directory" | "invitations" | "add"; listUrl: string; inviteUrl: string; directoryUrl: string };
  const data = JSON.parse(bootstrap.textContent || "{}") as Editor & {
    routes: NonNullable<typeof window.__AIST_ROUTES__>;
  };
  window.__AIST_ROUTES__ = data.routes;
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false, refetchOnWindowFocus: false } } });
  createRoot(container).render(
    <QueryClientProvider client={queryClient}>
      <AdminTheme>
        {data.mode === "directory" ? <AddUserDialog inviteUrl={data.inviteUrl} /> :
          data.mode === "access" ? <UserAccessPanel target={data.target} /> :
          data.mode === "invitations" ? <Invitations listUrl={data.listUrl} /> :
          data.mode === "review" ? <GoogleApprovalFields existing={data.existing} orgId={data.organizationId} /> :
          <AddUser inviteUrl={data.inviteUrl} directoryUrl={data.directoryUrl} />}
      </AdminTheme>
    </QueryClientProvider>,
  );
}

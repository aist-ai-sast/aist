import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createRoot } from "react-dom/client";

import { AdminTheme } from "../shared/AdminTheme";
import UserAccessPanel, { type AccessTarget } from "./UserAccessPanel";
import "./style.css";

const container = document.getElementById("aist-user-access-root");
const bootstrap = document.getElementById("aist-user-access-data");
if (container && bootstrap) {
  const data = JSON.parse(bootstrap.textContent || "{}") as {
    target: AccessTarget;
    routes: NonNullable<typeof window.__AIST_ROUTES__>;
  };
  window.__AIST_ROUTES__ = data.routes;
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false, refetchOnWindowFocus: false } } });
  createRoot(container).render(
    <QueryClientProvider client={queryClient}>
      <AdminTheme><UserAccessPanel target={data.target} /></AdminTheme>
    </QueryClientProvider>,
  );
}

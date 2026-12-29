import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createRoot } from "react-dom/client";

import { AdminTheme } from "../shared/AdminTheme";
import RetestSelection from "./RetestSelection";

const container = document.getElementById("aist-retest");
if (container) {
  const { previewUrl = "", startUrl = "", pipelinesUrl = "" } = container.dataset;
  createRoot(container).render(
    <QueryClientProvider client={new QueryClient()}>
      <AdminTheme>
        <RetestSelection previewUrl={previewUrl} startUrl={startUrl} pipelinesUrl={pipelinesUrl} />
      </AdminTheme>
    </QueryClientProvider>,
  );
}

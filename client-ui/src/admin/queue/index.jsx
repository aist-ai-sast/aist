import React from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createRoot } from "react-dom/client";
import { AdminTheme } from "../shared/AdminTheme";
import RunQueue from "./RunQueue.jsx";
import "./detail.css";

const container = document.getElementById("dast-queue");
if (container) {
  const { canOperate, ...addresses } = container.dataset;
  createRoot(container).render(
    <QueryClientProvider client={new QueryClient()}>
      <AdminTheme>
        <RunQueue {...addresses} canOperate={canOperate === "true"} />
      </AdminTheme>
    </QueryClientProvider>,
  );
}

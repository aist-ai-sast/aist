// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, expect, it, vi } from "vitest";

import { fetchJson } from "./api";
import { useOrgIntegrations, useProjectDastBindings, useProjectIntegrationOverrides, useWorkItems } from "./queries";

vi.mock("./api", async (importOriginal) => ({
  ...await importOriginal<typeof import("./api")>(),
  fetchJson: vi.fn(),
}));
vi.mock("./routes", () => ({ getRoute: (name: string) => `/${name}` }));

afterEach(cleanup);

const option = { id: 11, display_name: "Demo target", source_repo_key: "", requires_source_repository: false };
const override = { id: 12, project: 1, integration_type: "VPN", org_integration: null, config_override: {}, is_disabled: true };
const integration = {
  id: 13, organization: 1, integration_type: "VPN", integration_type_display: "VPN", name: "Demo VPN",
  config: {}, has_secret: true, is_active: true, allowed_actions: ["org_manage"],
  created: "2024-01-01T00:00:00Z", updated: "2024-01-01T00:00:00Z",
};
const workItem = { id: 14, external_key: "TEST-1", external_url: "https://issues.example.test/TEST-1", title: "Review finding" };

const cases = [
  { name: "DAST target choices", useList: () => useProjectDastBindings(1), row: option, expected: option },
  { name: "project overrides", useList: () => useProjectIntegrationOverrides(1), row: override, expected: override },
  { name: "organization integrations", useList: () => useOrgIntegrations(1), row: integration, expected: integration },
  { name: "finding work items", useList: () => useWorkItems(1), row: workItem, expected: {
    id: 14, externalKey: "TEST-1", externalUrl: workItem.external_url, title: workItem.title,
    statusCategory: "UNKNOWN", providerName: null, providerType: null, provider: null,
  } },
];

for (const scenario of cases) {
  it.each(["array", "envelope", "empty"])(`loads ${scenario.name} from a %s response`, async (shape) => {
    vi.mocked(fetchJson).mockResolvedValue(shape === "array" ? [scenario.row] : shape === "envelope" ? { results: [scenario.row] } : {});
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const wrapper = ({ children }: { children: ReactNode }) => <QueryClientProvider client={client}>{children}</QueryClientProvider>;
    const { result } = renderHook(() => scenario.useList(), { wrapper });
    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(result.current.data).toEqual(shape === "empty" ? [] : [scenario.expected]);
    client.clear();
  });
}

// @vitest-environment jsdom
import "@testing-library/jest-dom/vitest";

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { ReactNode } from "react";

import type {
  BuildEnvVariableStatus,
  ProjectIntegrationOverride,
  TicketOptionsTaskStatus,
  ValidationTaskStatus,
  WorkItemProviderSummary,
} from "../lib/queries";
import { ORG_INTEGRATION_TYPES } from "../lib/integrationTypes";
import { chooseSelectOption, installPopoverTestEnv, listSelectOptions } from "../lib/testPopoverEnv";
import type { Project } from "../types";

window.__AIST_ROUTES__ = {
  org_integration_validate_status_url: "/api/integrations/{integration_id}/validate/{task_id}/",
  work_item_provider_validate_status_url: "/api/work-item-providers/{provider_id}/validate/{task_id}/",
  work_item_provider_ticket_options_status_url: "/api/work-item-providers/{provider_id}/ticket-options/{task_id}/",
} as NonNullable<Window["__AIST_ROUTES__"]>;

let canManage = true;
vi.mock("../components/PermissionGate", () => ({
  default: ({ children, fallback = null, decision }: { children: ReactNode; fallback?: ReactNode; decision?: boolean }) =>
    (decision ?? canManage) ? children : fallback,
}));

// The account's creatable types and each row's allowed_actions come from the server; by default the
// page is seen by a platform administrator, who may manage every type.
let manageableTypes: string[] = [...ORG_INTEGRATION_TYPES];
vi.mock("../lib/permissions", () => ({
  useManageableIntegrationTypes: () => manageableTypes,
}));

const toastPush = vi.fn();
vi.mock("../components/ToastProvider", () => ({
  useToast: () => ({ push: toastPush }),
}));

let mockIntegrations: Array<{
  id: number;
  name: string;
  integration_type: string;
  is_active: boolean;
  has_secret: boolean;
  config: Record<string, string>;
  vpn_integration: number | null;
  build_env?: BuildEnvVariableStatus[];
  dast_state?: { validation_state: string; sync_status?: string; sync_error_code?: string };
  allowed_actions?: string[];
}> = [];
let mockValidationStatus: ValidationTaskStatus | undefined;
let mockProjects: Project[] = [];
let mockDastTargets: Array<Record<string, unknown>> = [];
let mockDastBindings: Array<Record<string, unknown>> = [];
const importDastMutateAsync = vi.fn().mockResolvedValue({ id: 7 });
const importDastReset = vi.fn();
const updateDastMutateAsync = vi.fn().mockResolvedValue({ id: 7 });
const updateDastReset = vi.fn();
const upsertBindingMutateAsync = vi.fn().mockResolvedValue({ id: 11 });
const deleteBindingMutateAsync = vi.fn().mockResolvedValue(undefined);
const createDastLaunchConfigMutateAsync = vi.fn().mockResolvedValue({ id: 31 });
const syncCapabilitiesMutateAsync = vi.fn().mockResolvedValue({ task_id: "sync-1" });
const disableDastMutateAsync = vi.fn().mockResolvedValue({ id: 7, is_active: false });
const deleteIntegrationMutateAsync = vi.fn().mockResolvedValue(undefined);
const createIntegrationMutateAsync = vi.fn().mockResolvedValue({ id: 21 });
const updateIntegrationMutateAsync = vi.fn().mockResolvedValue({ id: 21 });
const setOverrideMutateAsync = vi.fn().mockResolvedValue({});
const deleteOverrideMutateAsync = vi.fn().mockResolvedValue(undefined);
let mockOverrides: ProjectIntegrationOverride[] = [];
let mockWorkItemProviders: WorkItemProviderSummary[] = [];
const createProviderMutateAsync = vi.fn().mockResolvedValue({ id: 41 });
const updateProviderMutateAsync = vi.fn().mockResolvedValue({ id: 41 });
const listTicketOptionsMutateAsync = vi.fn().mockResolvedValue({ task_id: "options-1" });
let mockTicketOptionsStatus: TicketOptionsTaskStatus | undefined;

vi.mock("../lib/queries", async () => ({
  isDastSyncInFlight: (await vi.importActual<typeof import("../lib/queries")>("../lib/queries")).isDastSyncInFlight,
  useManageableOrgs: () => ({ data: [{ id: 1, name: "Acme" }], isLoading: false }),
  useOrgIntegrations: () => ({
    data: mockIntegrations.map((integration) => ({ allowed_actions: canManage ? ["org_manage"] : [], ...integration })),
    isLoading: false,
    isError: false,
  }),
  useWorkItemProviders: () => ({ data: mockWorkItemProviders, isLoading: false, isError: false }),
  useProjectIntegrationOverrides: () => ({ data: mockOverrides }),
  useProjects: () => ({ data: mockProjects }),
  useOrganizationDastTargets: () => ({ data: mockDastTargets, isLoading: false }),
  useProjectDastBindings: () => ({ data: mockDastBindings, isLoading: false }),
  useDastOnboardingTasks: () => ({ data: [] }),
  useDastOnboardingReceipt: () => ({ data: undefined }),
  useTaskStatus: (statusUrl: string | null) => ({
    data: statusUrl?.includes("/ticket-options/")
      ? mockTicketOptionsStatus
      : statusUrl?.startsWith("/api/integrations/")
        ? mockValidationStatus
        : undefined,
    timedOut: false,
  }),
}));

vi.mock("../lib/mutations", async () => ({
  useCreateDastOnboardingTask: () => ({ mutateAsync: vi.fn() }),
  useSendDastOnboardingCommand: () => ({ mutateAsync: vi.fn() }),
  invalidateDastLifecycleQueries: (
    await vi.importActual<typeof import("../lib/mutations")>("../lib/mutations")
  ).invalidateDastLifecycleQueries,
  useCreateOrgIntegration: () => ({ mutateAsync: createIntegrationMutateAsync, isPending: false }),
  useUpdateOrgIntegration: () => ({ mutateAsync: updateIntegrationMutateAsync, isPending: false }),
  useDeleteOrgIntegration: () => ({ mutateAsync: deleteIntegrationMutateAsync, isPending: false }),
  useDisableDastIntegration: () => ({ mutateAsync: disableDastMutateAsync, isPending: false }),
  useValidateOrgIntegration: () => ({ mutateAsync: vi.fn().mockResolvedValue({ task_id: "t1" }), isPending: false, variables: undefined }),
  useSyncDastCapabilities: () => ({ mutateAsync: syncCapabilitiesMutateAsync, isPending: false, variables: undefined }),
  useImportDastIntegration: () => ({ mutateAsync: importDastMutateAsync, reset: importDastReset, isPending: false }),
  useUpdateDastIntegrationOnboarding: () => ({ mutateAsync: updateDastMutateAsync, reset: updateDastReset, isPending: false }),
  useCreateWorkItemProvider: () => ({ mutateAsync: createProviderMutateAsync, isPending: false }),
  useUpdateWorkItemProvider: () => ({ mutateAsync: updateProviderMutateAsync, isPending: false }),
  useDeleteWorkItemProvider: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useValidateWorkItemProvider: () => ({ mutateAsync: vi.fn(), isPending: false, variables: undefined }),
  useListWorkItemProviderTicketOptions: () => ({ mutateAsync: listTicketOptionsMutateAsync, isPending: false }),
  useSetProjectIntegrationOverride: () => ({ mutateAsync: setOverrideMutateAsync, isPending: false }),
  useDeleteProjectIntegrationOverride: () => ({ mutateAsync: deleteOverrideMutateAsync, isPending: false }),
  useUpsertDastProjectBinding: () => ({ mutateAsync: upsertBindingMutateAsync, isPending: false }),
  useDeleteDastProjectBinding: () => ({ mutateAsync: deleteBindingMutateAsync, isPending: false }),
  useCreateDastLaunchConfig: () => ({ mutateAsync: createDastLaunchConfigMutateAsync, isPending: false }),
}));

import OrgIntegrationsPage from "./OrgIntegrationsPage";

function renderPage(
  queryClient = new QueryClient({
    defaultOptions: {
      queries: { retry: false },
      mutations: { retry: false },
    },
  }),
) {
  const tree = () => (
    <QueryClientProvider client={queryClient}>
      <OrgIntegrationsPage />
    </QueryClientProvider>
  );
  const view = render(tree());
  return { ...view, rerenderPage: () => view.rerender(tree()) };
}

function orgSection() {
  return screen.getByText("Org Integrations").closest("section")!;
}

/** Open a new integration form in the Org Integrations section, pick ``typeLabel`` and type ``name``. */
function startNewIntegration(typeLabel: string, name?: string) {
  const section = orgSection();
  fireEvent.click(within(section).getByRole("button", { name: /add/i }));
  const typeSelect = within(section).getByText("Type").closest("div")!;
  fireEvent.click(within(typeSelect).getByRole("combobox"));
  fireEvent.click(screen.getByRole("option", { name: typeLabel }));
  if (name !== undefined) {
    fireEvent.change(within(section).getByPlaceholderText("e.g. Production"), { target: { value: name } });
  }
  return section;
}

beforeEach(installPopoverTestEnv);

describe("OrgIntegrationsPage — DAST integration", () => {
  beforeEach(() => {
    mockIntegrations = [];
    mockProjects = [];
    mockDastTargets = [];
    mockDastBindings = [];
    canManage = true;
    vi.clearAllMocks();
  });

  afterEach(() => {
    cleanup();
  });

  it("shows Gateway URL and Integrator Token fields when DAST is selected", () => {
    renderPage();

    startNewIntegration("DAST");

    expect(screen.getByText("Gateway URL")).toBeInTheDocument();
    expect(screen.getByText("Integrator Token")).toBeInTheDocument();
  });

  it("renders an existing DAST integration with the DAST badge and a working Validate action", async () => {
    mockIntegrations = [
      {
        id: 7,
        name: "Primary DAST gateway",
        integration_type: "DAST",
        is_active: true,
        has_secret: true,
        config: { gateway_url: "https://dast-gateway.internal" },
        vpn_integration: null,
      },
    ];

    renderPage();

    expect(screen.getByText("DAST")).toBeInTheDocument();
    expect(screen.getByText("Primary DAST gateway")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /validate/i }));
  });

  it("disables an active DAST integration without offering destructive delete", async () => {
    mockIntegrations = [{
      id: 7,
      name: "Primary DAST gateway",
      integration_type: "DAST",
      is_active: true,
      has_secret: true,
      config: { gateway_url: "https://gateway.example" },
      vpn_integration: null,
    }];
    vi.spyOn(window, "confirm").mockReturnValue(true);

    renderPage();
    expect(screen.queryByRole("button", { name: "Delete" })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Disable" }));

    await waitFor(() => expect(disableDastMutateAsync).toHaveBeenCalledWith(7));
    expect(window.confirm).toHaveBeenCalledWith(expect.stringContaining("history"));
    expect(deleteIntegrationMutateAsync).not.toHaveBeenCalled();
  });

  it("deletes only an inactive DAST integration with an explicit dependency warning", async () => {
    mockIntegrations = [{
      id: 7,
      name: "Retired DAST gateway",
      integration_type: "DAST",
      is_active: false,
      has_secret: true,
      config: { gateway_url: "https://gateway.example" },
      vpn_integration: null,
    }];
    vi.spyOn(window, "confirm").mockReturnValue(true);

    renderPage();
    fireEvent.click(screen.getByRole("button", { name: "Delete" }));

    await waitFor(() => expect(deleteIntegrationMutateAsync).toHaveBeenCalledWith(7));
    expect(window.confirm).toHaveBeenCalledWith(expect.stringContaining("Targets, bindings, presets, schedules"));
    expect(disableDastMutateAsync).not.toHaveBeenCalled();
  });

  it("does not render the misleading Active checkbox while editing DAST", () => {
    mockIntegrations = [{
      id: 7,
      name: "Primary DAST gateway",
      integration_type: "DAST",
      is_active: true,
      has_secret: true,
      config: {
        gateway_url: "https://gateway.example",
        ca_bundle: "",
        integrator_public_id: "pub_aist",
        server_fingerprint: "sha256:fingerprint",
      },
      vpn_integration: null,
    }];

    renderPage();
    fireEvent.click(screen.getByRole("button", { name: /edit/i }));

    expect(screen.queryByLabelText("Active")).not.toBeInTheDocument();
  });

  it("imports a versioned bundle and clears token-bearing UI and mutation state after submit", async () => {
    renderPage();
    const section = startNewIntegration("DAST", "Primary DAST");
    fireEvent.click(within(section).getAllByRole("button", { name: "Show" })[0]);
    const bundle = {
      bundle_version: 1,
      gateway_url: "https://gateway.example",
      ca_bundle: "",
      contract_major: 2,
      integrator_public_id: "pub_aist",
      server_fingerprint: "sha256:fingerprint",
      token: "pub_aist.one-time-token",
    };
    fireEvent.change(within(section).getByPlaceholderText(/bundle_version/), {
      target: { value: JSON.stringify(bundle) },
    });
    fireEvent.click(within(section).getByRole("button", { name: "Load bundle" }));
    fireEvent.click(within(section).getByRole("button", { name: "Create" }));

    await waitFor(() => expect(importDastMutateAsync).toHaveBeenCalled());
    expect(importDastMutateAsync).toHaveBeenCalledWith(expect.objectContaining({ bundle }));
    expect(importDastReset).toHaveBeenCalled();
    expect(updateDastReset).toHaveBeenCalled();
    expect(screen.queryByDisplayValue(bundle.token)).not.toBeInTheDocument();
  });

  it("renames an existing DAST integration without re-entering the integrator token", async () => {
    // The stored token is never sent back to the UI, so a rename has to go out without a bundle.
    // Sending one built from what the form holds would carry an empty token and be rejected.
    mockIntegrations = [
      {
        id: 7,
        name: "Primary DAST gateway",
        integration_type: "DAST",
        is_active: true,
        has_secret: true,
        config: {
          gateway_url: "https://gateway.example",
          ca_bundle: "",
          integrator_public_id: "pub_aist",
          server_fingerprint: "sha256:fingerprint",
        },
        vpn_integration: null,
      },
    ];

    renderPage();
    const section = orgSection();
    fireEvent.click(within(section).getByRole("button", { name: /edit/i }));
    fireEvent.change(within(section).getByPlaceholderText("e.g. Production"), {
      target: { value: "Renamed gateway" },
    });
    fireEvent.click(within(section).getByRole("button", { name: "Save changes" }));

    await waitFor(() => expect(updateDastMutateAsync).toHaveBeenCalled());
    expect(updateDastMutateAsync).toHaveBeenCalledWith({
      integrationId: 7,
      payload: { name: "Renamed gateway", vpn_integration_id: null },
    });
  });

  it("requires the integrator token before a changed DAST connection can be saved", () => {
    // Connection fields only reach the backend inside a bundle. Without the token there is no
    // bundle, so an edit to them would be silently dropped — the control has to block instead.
    mockIntegrations = [
      {
        id: 7,
        name: "Primary DAST gateway",
        integration_type: "DAST",
        is_active: true,
        has_secret: true,
        config: {
          gateway_url: "https://gateway.example",
          ca_bundle: "",
          integrator_public_id: "pub_aist",
          server_fingerprint: "sha256:fingerprint",
        },
        vpn_integration: null,
      },
    ];

    renderPage();
    const section = orgSection();
    fireEvent.click(within(section).getByRole("button", { name: /edit/i }));
    const save = within(section).getByRole("button", { name: "Save changes" });
    expect(save).toBeEnabled();

    fireEvent.change(within(section).getByDisplayValue("https://gateway.example"), {
      target: { value: "https://moved-gateway.example:8443" },
    });

    expect(within(section).getByRole("button", { name: "Save changes" })).toBeDisabled();
  });

  it("hides mutation controls when manage-access permission is absent", () => {
    mockIntegrations = [
      {
        id: 7,
        name: "Primary DAST gateway",
        integration_type: "DAST",
        is_active: true,
        has_secret: true,
        config: { gateway_url: "https://gateway.example", server_fingerprint: "sha256:fingerprint" },
        vpn_integration: null,
      },
    ];
    canManage = false;

    renderPage();

    expect(screen.getByText("Primary DAST gateway")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /add|edit|delete|validate/i })).not.toBeInTheDocument();
  });
});

describe("OrgIntegrationsPage — Google Auth", () => {
  beforeEach(() => {
    mockIntegrations = [];
    mockProjects = [];
    mockOverrides = [];
    canManage = true;
    vi.clearAllMocks();
  });
  afterEach(cleanup);

  it("creates an organization Google client with the secret outside public config", async () => {
    renderPage();
    startNewIntegration("Google Auth", "Corporate Google");
    expect(screen.getByRole("button", { name: "Create" })).toBeDisabled();
    fireEvent.change(screen.getByLabelText("Client ID"), { target: { value: "corp.apps.googleusercontent.com" } });
    fireEvent.change(screen.getByLabelText("Client Secret"), { target: { value: "oauth-test-secret" } });
    expect(screen.queryByText("VPN Integration")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Create" }));
    await waitFor(() => expect(createIntegrationMutateAsync).toHaveBeenCalledWith({
      integration_type: "GOOGLE_AUTH", name: "Corporate Google", is_active: true,
      config: { client_id: "corp.apps.googleusercontent.com" }, secret: "oauth-test-secret",
    }));
  });

  it("edits the client without resubmitting its stored secret", async () => {
    mockIntegrations = [{ id: 21, name: "Corporate Google", integration_type: "GOOGLE_AUTH", is_active: true,
      has_secret: true, config: { client_id: "corp.apps.googleusercontent.com" }, vpn_integration: null }];
    renderPage();
    fireEvent.click(within(orgSection()).getByRole("button", { name: "Edit" }));
    expect(screen.getByLabelText(/Client Secret/)).toHaveValue("");
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(updateIntegrationMutateAsync).toHaveBeenCalled());
    expect(updateIntegrationMutateAsync.mock.calls[0][0]).not.toHaveProperty("payload.secret");
  });
});

describe("OrgIntegrationsPage — admin-only target onboarding", () => {
  afterEach(() => cleanup());
  it("never offers target onboarding, binding editing, or catalog synchronization in the client portal", () => {
    canManage = true;
    mockIntegrations = [{ id: 7, name: "DAST", integration_type: "DAST", is_active: true,
      has_secret: true, config: {}, vpn_integration: null, dast_state: { validation_state: "READY" } }];
    renderPage();
    expect(screen.queryByText("DAST Target Bindings")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Add a new target|Synchronize|Bind existing target/ })).not.toBeInTheDocument();
  });
});

describe("OrgIntegrationsPage — build environment integration", () => {
  const storedConan = {
    id: 21,
    name: "conan",
    integration_type: "BUILD_ENV",
    is_active: true,
    has_secret: false,
    config: {},
    vpn_integration: null,
    build_env: [
      { name: "CONAN_LOGIN_USERNAME_ACME", has_value: true },
      { name: "CONAN_PASSWORD_ACME", has_value: true },
      { name: "OLD_TOKEN", has_value: true },
    ],
  };

  beforeEach(() => {
    mockIntegrations = [];
    mockProjects = [];
    mockOverrides = [];
    canManage = true;
    vi.clearAllMocks();
  });

  afterEach(() => cleanup());

  function startNewBuildEnv() {
    startNewIntegration("Build environment", "conan");
  }

  function addVariable(name: string, value: string) {
    fireEvent.click(screen.getByRole("button", { name: "+ Add variable" }));
    const names = screen.getAllByLabelText("Variable name");
    const values = screen.getAllByPlaceholderText("value");
    fireEvent.change(names[names.length - 1], { target: { value: name } });
    fireEvent.change(values[values.length - 1], { target: { value } });
  }

  it("creates the integration with its variables and no access token", async () => {
    renderPage();
    startNewBuildEnv();
    expect(screen.queryByText("Access Token")).not.toBeInTheDocument();

    addVariable("CONAN_LOGIN_USERNAME_ACME", "ci-bot");
    addVariable("CONAN_PASSWORD_ACME", "remote-password");
    fireEvent.click(screen.getByRole("button", { name: "Create" }));

    await waitFor(() => expect(createIntegrationMutateAsync).toHaveBeenCalledTimes(1));
    const payload = createIntegrationMutateAsync.mock.calls[0][0];
    expect(payload).toMatchObject({
      integration_type: "BUILD_ENV",
      name: "conan",
      build_env: [
        { name: "CONAN_LOGIN_USERNAME_ACME", value: "ci-bot" },
        { name: "CONAN_PASSWORD_ACME", value: "remote-password" },
      ],
    });
    expect(payload).not.toHaveProperty("secret");
  });

  it("cannot save a new variable without a value", () => {
    renderPage();
    startNewBuildEnv();

    addVariable("CONAN_PASSWORD_ACME", "");

    expect(screen.getByRole("button", { name: "Create" })).toBeDisabled();
  });

  it("lists the integration with its variable count", () => {
    mockIntegrations = [storedConan];

    renderPage();

    expect(within(orgSection()).getByText("conan")).toBeInTheDocument();
    expect(within(orgSection()).getByText("3 variables")).toBeInTheDocument();
  });

  it("rotates one value, keeps another and removes a third in one save", async () => {
    mockIntegrations = [storedConan];
    renderPage();
    fireEvent.click(within(orgSection()).getByRole("button", { name: "Edit" }));

    const names = screen.getAllByLabelText("Variable name");
    expect(names.map((input) => (input as HTMLInputElement).value)).toEqual([
      "CONAN_LOGIN_USERNAME_ACME",
      "CONAN_PASSWORD_ACME",
      "OLD_TOKEN",
    ]);
    names.forEach((input) => expect(input).toBeDisabled());
    const values = screen.getAllByPlaceholderText("stored — leave blank to keep");
    values.forEach((input) => expect((input as HTMLInputElement).value).toBe(""));

    fireEvent.change(values[1], { target: { value: "rotated-password" } });
    fireEvent.click(screen.getByRole("button", { name: "Remove OLD_TOKEN" }));
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));

    await waitFor(() => expect(updateIntegrationMutateAsync).toHaveBeenCalledTimes(1));
    expect(updateIntegrationMutateAsync.mock.calls[0][0]).toMatchObject({
      integrationId: 21,
      payload: {
        build_env: [
          { name: "CONAN_LOGIN_USERNAME_ACME" },
          { name: "CONAN_PASSWORD_ACME", value: "rotated-password" },
        ],
      },
    });
    expect(updateIntegrationMutateAsync.mock.calls[0][0].payload.build_env[0]).not.toHaveProperty("value");
  });

  async function openProjectOverrides(allowedActions: Project["allowedActions"]) {
    mockIntegrations = [storedConan];
    // As the server sends it to a platform administrator: every overridable type when the project is operable.
    const overridableIntegrationTypes = allowedActions.includes("project_operate")
      ? ORG_INTEGRATION_TYPES.filter((type) => type !== "GOOGLE_AUTH")
      : [];
    mockProjects = [{
      id: 9, name: "acme-client", organizationId: 1, productId: 3, fullRiskAcceptance: true, allowedActions,
      overridableIntegrationTypes,
    }];
    const { rerenderPage } = renderPage();
    const overrides = within(screen.getByText("Per-Project Overrides").closest("section")!);
    await chooseSelectOption(overrides.getByRole("combobox"), "acme-client");
    return { overrides, rerenderPage };
  }

  it("shows the saved Build environment override and the restored organization default", async () => {
    setOverrideMutateAsync.mockImplementationOnce(async ({ integrationType, isDisabled }) => {
      mockOverrides = [{
        id: 5, project: 9, integration_type: integrationType, org_integration: null, config_override: {}, is_disabled: isDisabled,
      }];
    });
    deleteOverrideMutateAsync.mockImplementationOnce(async (type) => {
      mockOverrides = mockOverrides.filter((item) => item.integration_type !== type);
    });
    const { overrides, rerenderPage } = await openProjectOverrides(["project_operate"]);
    const toggle = () => overrides.getByLabelText("Disable Build environment");
    fireEvent.click(toggle());
    await waitFor(() => expect(toastPush).toHaveBeenCalledWith("Build environment disabled for this project.", "success"));
    rerenderPage();
    expect(toggle()).toBeChecked();
    expect(overrides.getByText("disabled for this project")).toBeInTheDocument();
    fireEvent.click(toggle());
    await waitFor(() => expect(deleteOverrideMutateAsync).toHaveBeenCalledWith("BUILD_ENV"));
    rerenderPage();
    expect(toggle()).not.toBeChecked();
    expect(overrides.queryByText("disabled for this project")).not.toBeInTheDocument();
  });

  it("shows a project's overrides read-only to someone who cannot operate the project", async () => {
    mockOverrides = [{
      id: 5, project: 9, integration_type: "BUILD_ENV", org_integration: 21, config_override: {}, is_disabled: false,
    }];
    const { overrides } = await openProjectOverrides([]);
    expect(overrides.getByText(/changing them requires Maintainer or Owner on the project/)).toBeInTheDocument();
    const [, buildEnvPicker] = overrides.getAllByRole("combobox");
    expect(buildEnvPicker).toBeDisabled();
    expect(overrides.getByLabelText("Disable Build environment")).toBeDisabled();
    expect(overrides.queryByTitle("Clear override")).not.toBeInTheDocument();
  });

});

describe("OrgIntegrationsPage — source control, VPN, Claude and notification integrations", () => {
  const officeVpn = {
    id: 5,
    name: "Office VPN",
    integration_type: "VPN",
    is_active: true,
    has_secret: false,
    config: {},
    vpn_integration: null,
  };

  beforeEach(() => {
    mockIntegrations = [];
    canManage = true;
    vi.clearAllMocks();
  });

  afterEach(() => cleanup());

  it("creates a self-hosted GitLab integration routed through the organization's VPN", async () => {
    mockIntegrations = [officeVpn];
    renderPage();
    const section = startNewIntegration("GitLab", "Internal GitLab");
    fireEvent.change(within(section).getByPlaceholderText("https://gitlab.com"), {
      target: { value: " https://git.example.test " },
    });
    fireEvent.change(within(section).getByLabelText("Access Token"), { target: { value: " glpat-token " } });
    fireEvent.click(within(section).getByRole("combobox", { name: "VPN Integration" }));
    fireEvent.click(screen.getByRole("option", { name: "Office VPN" }));
    fireEvent.click(within(section).getByRole("button", { name: "Create" }));

    await waitFor(() => expect(createIntegrationMutateAsync).toHaveBeenCalledTimes(1));
    expect(createIntegrationMutateAsync).toHaveBeenCalledWith({
      integration_type: "GITLAB",
      name: "Internal GitLab",
      config: { base_url: "https://git.example.test" },
      is_active: true,
      vpn_integration: 5,
      secret: "glpat-token",
    });
  });

  it("updates a VPN integration with only the credentials the operator entered", async () => {
    mockIntegrations = [officeVpn];
    renderPage();
    const section = orgSection();
    fireEvent.click(within(section).getByRole("button", { name: /edit/i }));
    expect(within(section).queryByText("VPN Integration")).not.toBeInTheDocument();
    fireEvent.change(within(section).getByLabelText("Username"), { target: { value: " ci-bot " } });
    fireEvent.change(within(section).getByPlaceholderText("10.0.0.1"), { target: { value: "10.8.0.1" } });
    fireEvent.click(within(section).getByRole("button", { name: "Save changes" }));

    await waitFor(() => expect(updateIntegrationMutateAsync).toHaveBeenCalledTimes(1));
    const { integrationId, payload } = updateIntegrationMutateAsync.mock.calls[0][0];
    expect(integrationId).toBe(5);
    expect(payload).toEqual({
      integration_type: "VPN",
      name: "Office VPN",
      config: { ping_target: "10.8.0.1" },
      is_active: true,
      vpn_secret: { vpn_username: "ci-bot" },
    });
    expect(payload).not.toHaveProperty("secret");
    expect(payload.vpn_integration).toBeUndefined();
  });

  it("creates a Claude Code integration that authenticates with the pasted OAuth token", async () => {
    renderPage();
    const section = startNewIntegration("Claude Code", "Triage");
    expect(within(section).getByText("claude setup-token")).toBeInTheDocument();
    fireEvent.change(within(section).getByLabelText("Access Token"), { target: { value: "oauth-token" } });
    fireEvent.click(within(section).getByRole("button", { name: "Create" }));

    await waitFor(() => expect(createIntegrationMutateAsync).toHaveBeenCalledTimes(1));
    expect(createIntegrationMutateAsync).toHaveBeenCalledWith({
      integration_type: "CLAUDE_CODE",
      name: "Triage",
      config: { auth_mode: "oauth" },
      is_active: true,
      vpn_integration: null,
      secret: "oauth-token",
    });
  });

  it("asks for the Slack default channel before a Slack integration can be created", () => {
    renderPage();
    const section = startNewIntegration("Slack", "Alerts");
    expect(within(section).getByText("Bot Token")).toBeInTheDocument();
    expect(within(section).getByRole("button", { name: "Create" })).toBeDisabled();

    fireEvent.change(within(section).getByPlaceholderText("#alerts or channel ID"), { target: { value: "#security" } });

    expect(within(section).getByRole("button", { name: "Create" })).toBeEnabled();
  });

  it("creates an Email integration from its sender address, without a token", async () => {
    renderPage();
    const section = startNewIntegration("Email", "Mailer");
    expect(within(section).queryByText(/Token/)).not.toBeInTheDocument();
    expect(within(section).getByRole("button", { name: "Create" })).toBeDisabled();

    fireEvent.change(within(section).getByPlaceholderText("noreply@example.com"), {
      target: { value: "security@example.test" },
    });
    fireEvent.click(within(section).getByRole("button", { name: "Create" }));

    await waitFor(() => expect(createIntegrationMutateAsync).toHaveBeenCalledTimes(1));
    expect(createIntegrationMutateAsync).toHaveBeenCalledWith({
      integration_type: "EMAIL",
      name: "Mailer",
      config: { from_email: "security@example.test" },
      is_active: true,
      vpn_integration: null,
    });
  });
});

describe("OrgIntegrationsPage — ticket creation", () => {
  const appsecJira: WorkItemProviderSummary = {
    id: 41,
    name: "AppSec Jira",
    providerType: "JIRA",
    providerTypeDisplay: "Jira",
    baseUrl: "https://tracker.example.test",
    syncEnabled: true,
    hasToken: true,
    vpnIntegrationId: null,
    canCreateTickets: true,
    ticketCreation: {
      enabled: true,
      project_key: "VULN",
      issue_type: "Security Review",
      priority_by_severity: { Critical: "Urgent" },
      link_created_tickets: false,
    },
  };

  function providerSection() {
    return screen.getByText("Work Item Providers").closest("section")!;
  }

  /** The tracker offers ``issueTypes``; each issue type maps to its priorities, or null when it cannot be given one. */
  function trackerOffers(issueTypes: string[], prioritiesByType: Record<string, string[] | null>) {
    listTicketOptionsMutateAsync.mockImplementation(async ({ issueType }: { issueType: string }) => {
      const priorities = prioritiesByType[issueType];
      mockTicketOptionsStatus = {
        state: "SUCCESS",
        done: true,
        issue_types: issueTypes,
        priorities_for: issueType in prioritiesByType ? issueType : "",
        priorities: priorities ?? [],
        priority_settable: Boolean(priorities),
        detail: "",
      };
      return { task_id: `options-${issueType || "types"}` };
    });
  }

  async function chooseOption(container: HTMLElement, field: string, option: string) {
    await chooseSelectOption(await within(container).findByRole("combobox", { name: field }), option);
  }

  beforeEach(() => {
    mockIntegrations = [];
    mockWorkItemProviders = [];
    mockTicketOptionsStatus = undefined;
    canManage = true;
    vi.clearAllMocks();
    listTicketOptionsMutateAsync.mockResolvedValue({ task_id: "options-1" });
  });

  afterEach(() => cleanup());

  it("offers ticket creation only on a saved provider whose tracker can file tickets", () => {
    mockWorkItemProviders = [
      { ...appsecJira, id: 42, name: "Issues on GitHub", providerType: "GITHUB", canCreateTickets: false },
    ];
    renderPage();
    const section = providerSection();

    fireEvent.click(within(section).getByRole("button", { name: /add/i }));
    expect(within(section).queryByLabelText(/Create a ticket for each new finding/)).not.toBeInTheDocument();
    fireEvent.click(within(section).getByRole("button", { name: /cancel/i }));

    fireEvent.click(within(section).getByRole("button", { name: /edit/i }));
    expect(within(section).queryByLabelText(/Create a ticket for each new finding/)).not.toBeInTheDocument();
  });

  it("files tickets as an issue type and with priorities chosen from the ones the tracker offers", async () => {
    mockWorkItemProviders = [appsecJira];
    trackerOffers(["Bug", "Task"], { Task: ["Blocker", "Major", "Minor"] });
    renderPage();
    const section = providerSection();
    fireEvent.click(within(section).getByRole("button", { name: /edit/i }));
    fireEvent.change(within(section).getByPlaceholderText("e.g. SEC"), { target: { value: "APPSEC" } });

    fireEvent.click(within(section).getByRole("button", { name: "Load from tracker" }));
    await chooseOption(section, "Issue type", "Task");
    await waitFor(() =>
      expect(listTicketOptionsMutateAsync).toHaveBeenLastCalledWith({ providerId: 41, projectKey: "APPSEC", issueType: "Task" }),
    );
    await chooseOption(section, "Critical", "Blocker");
    await chooseOption(section, "High", "Major");
    fireEvent.click(within(section).getByRole("button", { name: "Save changes" }));

    await waitFor(() => expect(updateProviderMutateAsync).toHaveBeenCalledTimes(1));
    expect(updateProviderMutateAsync.mock.calls[0][0].payload.ticket_creation).toEqual({
      enabled: true,
      project_key: "APPSEC",
      issue_type: "Task",
      priority_by_severity: { Critical: "Blocker", High: "Major" },
      link_created_tickets: false,
    });
  });

  it("says when the tracker does not let the chosen issue type be given a priority", async () => {
    mockWorkItemProviders = [appsecJira];
    trackerOffers(["Bug", "Task"], { Task: null });
    renderPage();
    const section = providerSection();
    fireEvent.click(within(section).getByRole("button", { name: /edit/i }));

    fireEvent.click(within(section).getByRole("button", { name: "Load from tracker" }));
    await chooseOption(section, "Issue type", "Task");

    expect(
      await within(section).findByText(/The tracker does not let Task issues be given a priority/),
    ).toBeInTheDocument();
    expect(within(section).queryByRole("combobox", { name: "Critical" })).not.toBeInTheDocument();
  });

  it("shows why the tracker could not list the project's options", async () => {
    mockWorkItemProviders = [appsecJira];
    mockTicketOptionsStatus = {
      state: "SUCCESS",
      done: true,
      issue_types: [],
      priorities_for: "",
      priorities: [],
      priority_settable: false,
      detail: "Jira project 'APPSEC' is not available (HTTP 404).",
    };
    renderPage();
    const section = providerSection();
    fireEvent.click(within(section).getByRole("button", { name: /edit/i }));
    fireEvent.change(within(section).getByPlaceholderText("e.g. SEC"), { target: { value: "APPSEC" } });

    fireEvent.click(within(section).getByRole("button", { name: "Load from tracker" }));

    await waitFor(() =>
      expect(toastPush).toHaveBeenCalledWith("Jira project 'APPSEC' is not available (HTTP 404).", "error"),
    );
  });

  it("shows a provider's stored ticket creation and saves it switched off", async () => {
    mockWorkItemProviders = [appsecJira];
    renderPage();
    const section = providerSection();
    fireEvent.click(within(section).getByRole("button", { name: /edit/i }));
    expect(within(section).getByPlaceholderText("e.g. SEC")).toHaveValue("VULN");
    expect(within(section).getByRole("combobox", { name: "Issue type" })).toHaveTextContent("Security Review");
    expect(within(section).getByRole("combobox", { name: "Critical" })).toHaveTextContent("Urgent");

    fireEvent.click(within(section).getByLabelText(/Create a ticket for each new finding/));
    fireEvent.click(within(section).getByRole("button", { name: "Save changes" }));

    await waitFor(() => expect(updateProviderMutateAsync).toHaveBeenCalledTimes(1));
    const { providerId, payload } = updateProviderMutateAsync.mock.calls[0][0];
    expect(providerId).toBe(41);
    expect(payload.ticket_creation).toEqual({
      enabled: false,
      project_key: "VULN",
      issue_type: "Security Review",
      priority_by_severity: { Critical: "Urgent" },
      link_created_tickets: false,
    });
  });
});

describe("OrgIntegrationsPage — an organization Maintainer and platform-administered integrations", () => {
  beforeEach(() => {
    mockProjects = [];
    mockOverrides = [];
    canManage = true;
    manageableTypes = ORG_INTEGRATION_TYPES.filter((type) => type !== "DAST" && type !== "BUILD_ENV");
    vi.clearAllMocks();
  });

  afterEach(() => {
    manageableTypes = [...ORG_INTEGRATION_TYPES];
    cleanup();
  });

  it("shows a build environment row without its controls and keeps the Maintainer's own GitLab editable", () => {
    mockIntegrations = [
      { id: 21, name: "conan", integration_type: "BUILD_ENV", is_active: true, has_secret: false, config: {},
        vpn_integration: null, build_env: [], allowed_actions: [] },
      { id: 22, name: "corp-gitlab", integration_type: "GITLAB", is_active: true, has_secret: true,
        config: { base_url: "https://gitlab.acme.example" }, vpn_integration: null },
    ];

    renderPage();

    const buildEnvRow = screen.getByText("conan").closest("div.rounded-2xl")!;
    const gitlabRow = screen.getByText("corp-gitlab").closest("div.rounded-2xl")!;
    expect(within(buildEnvRow as HTMLElement).getByText("Managed by the platform administrator")).toBeInTheDocument();
    expect(within(buildEnvRow as HTMLElement).queryByRole("button", { name: /edit/i })).toBeNull();
    expect(within(gitlabRow as HTMLElement).getByRole("button", { name: /edit/i })).toBeInTheDocument();
  });

  it("does not offer DAST or build environment when adding an integration", async () => {
    mockIntegrations = [];
    renderPage();
    const section = orgSection();
    fireEvent.click(within(section).getByRole("button", { name: /add/i }));

    const offered = await listSelectOptions(within(within(section).getByText("Type").closest("div")!).getByRole("combobox"));
    expect(offered).toContain("VPN");
    expect(offered).not.toContain("DAST");
    expect(offered).not.toContain("Build environment");
  });

  it("leaves the build environment override of an operable project to the platform administrator", async () => {
    mockIntegrations = [
      { id: 21, name: "conan", integration_type: "BUILD_ENV", is_active: true, has_secret: false, config: {},
        vpn_integration: null, build_env: [], allowed_actions: [] },
      { id: 23, name: "office-vpn", integration_type: "VPN", is_active: true, has_secret: true, config: {},
        vpn_integration: null },
    ];
    mockProjects = [{
      id: 9, name: "acme-client", organizationId: 1, productId: 3, fullRiskAcceptance: true,
      allowedActions: ["project_operate"], overridableIntegrationTypes: ["VPN"],
    }];
    renderPage();
    const overrides = within(screen.getByText("Per-Project Overrides").closest("section")!);
    await chooseSelectOption(overrides.getByRole("combobox"), "acme-client");

    expect(overrides.getByRole("checkbox", { name: "Disable Build environment" })).toBeDisabled();
    expect(overrides.getByRole("combobox", { name: "Build environment" })).toBeDisabled();
    expect(overrides.getByRole("checkbox", { name: "Disable VPN" })).toBeEnabled();
  });
});

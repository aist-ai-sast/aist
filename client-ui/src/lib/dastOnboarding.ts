import type { RJSFSchema, UiSchema } from "@rjsf/utils";

export interface OnboardingBlock {
  id: string;
  kind: string;
  title: string;
  data_key: string;
  required: boolean;
  columns: Record<string, string>;
}

export interface OnboardingAction {
  id: string;
  label: string;
  method: "POST" | "PATCH" | "DELETE";
  href: string;
  input_key?: "values" | "";
  transport?: "json" | "file" | "multipart";
  file_input?: { field: string; label: string; file_name_field: string } | null;
  form_schema: RJSFSchema;
  ui_schema: UiSchema;
  confirmation: string;
  context?: Record<string, string | number>;
  after_block?: string;
  collapsed?: boolean;
  file_name_field?: string;
}

export interface OnboardingDocument {
  contract_version: number;
  descriptor_digest: string;
  title: string;
  description: string;
  required_renderers: string[];
  blocks: OnboardingBlock[];
  actions: OnboardingAction[];
  data: Record<string, unknown>;
}

export type OnboardingTask = {
  id: string;
  document: OnboardingDocument | Record<string, never>;
  provider_state: string;
  error_code: string;
  created: string;
  binding_results?: Record<string, { target: string; revision: string; binding_id?: number | null; error_code: string }>;
};

export type OnboardingReceipt = {
  request_id: string;
  state: "pending" | "accepted" | "refused";
  error_code: string;
};

export type OnboardingDecision = {
  action: string;
  values: Record<string, unknown>;
  context: NonNullable<OnboardingAction["context"]>;
  descriptor_digest: string;
  request_id: string;
};

export const ONBOARDING_KIND = {
  FORM: "form", TEXT: "text", CONVERSATION: "conversation", TABLE: "table", CHECKS: "checks", DIFF: "diff", FILE: "file", MULTIPART: "multipart",
} as const;
export type OnboardingKind = typeof ONBOARDING_KIND[keyof typeof ONBOARDING_KIND];
export const ONBOARDING_RENDERERS: ReadonlySet<string> = new Set(Object.values(ONBOARDING_KIND));

export const ONBOARDING_ERROR = {
  BINDING_AUTHORITY_REVOKED: "BINDING_AUTHORITY_REVOKED",
  BINDING_CATALOG_PENDING: "BINDING_CATALOG_PENDING",
  BINDING_REVIEW_REQUIRED: "BINDING_REVIEW_REQUIRED",
  AUTHORITY_REVOKED: "AUTHORITY_REVOKED",
  INTEGRATION_UNAVAILABLE: "INTEGRATION_UNAVAILABLE",
  INTEGRATION_NOT_READY: "INTEGRATION_NOT_READY",
  ACTION_UNAVAILABLE: "ACTION_UNAVAILABLE",
  PROVIDER_CONTRACT_INVALID: "PROVIDER_CONTRACT_INVALID",
  INTERNAL_DELIVERY_ERROR: "INTERNAL_DELIVERY_ERROR",
} as const;
export type OnboardingErrorCode = typeof ONBOARDING_ERROR[keyof typeof ONBOARDING_ERROR];

export function unsupportedOnboardingRequirements(document: OnboardingDocument): string[] {
  return [...new Set([
    ...(document.contract_version === 1 ? [] : [`contract:${document.contract_version}`]),
    ...document.required_renderers.filter((kind) => !ONBOARDING_RENDERERS.has(kind)),
    ...document.blocks.filter((block) => block.required && !ONBOARDING_RENDERERS.has(block.kind)).map((block) => block.kind),
    ...document.actions.filter((action) => action.transport && !["json", "file", "multipart"].includes(action.transport))
      .map((action) => `transport:${action.transport}`),
  ])];
}

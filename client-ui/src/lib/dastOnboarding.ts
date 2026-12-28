import type { RJSFSchema, UiSchema } from "@rjsf/utils";

export interface OnboardingBlock {
  id: string;
  kind: string;
  title: string;
  data_key: string;
  required: boolean;
  /** In reading order. Documents stored before AIST kept that order hold an object instead. */
  columns: { key: string; label: string }[] | Record<string, string>;
  /** The tab this block belongs to; empty keeps it in view on every tab. */
  tab?: string;
  /** Entries in the block, shown in its tab's heading. */
  count?: number | null;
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
  prominent?: boolean;
  file_name_field?: string;
}

export interface OnboardingDocument {
  contract_version: number;
  descriptor_digest: string;
  title: string;
  /** The task's state in DAST's words; empty from an earlier DAST. */
  status?: string;
  description: string;
  required_renderers: string[];
  blocks: OnboardingBlock[];
  actions: OnboardingAction[];
  data: Record<string, unknown>;
}

/** A task as the list shows it; its document is read from the task itself. */
export type OnboardingSummary = {
  id: string;
  integration: number;
  title: string | null;
  /** The state in DAST's words; an earlier DAST sends none. */
  status: string | null;
  /** Changes with the document, so an unchanged one is not read again. */
  document_version: string;
  provider_task_id: string;
  provider_state: string;
  error_code: string;
  created: string;
  fetched_at: string | null;
  deleting: boolean;
  binding_results?: Record<string, { target: string; revision: string; binding_id?: number | null; error_code: string }>;
};

export type OnboardingTask = Omit<OnboardingSummary, "title" | "status" | "document_version"> & {
  document: OnboardingDocument | Record<string, never>;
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
  STAGES: "stages", NOTICE: "notice", FACTS: "facts", POINTS: "points", FILES: "files",
} as const;
export type OnboardingKind = typeof ONBOARDING_KIND[keyof typeof ONBOARDING_KIND];
export const ONBOARDING_RENDERERS: ReadonlySet<string> = new Set(Object.values(ONBOARDING_KIND));

/** What AIST's own delivery codes mean to the person reading them. */
const ONBOARDING_ERROR_TEXT: Record<string, string> = {
  BINDING_AUTHORITY_REVOKED: "Not bound to this project: whoever approved it can no longer change the project. Bind it under Project bindings.",
  BINDING_CATALOG_PENDING: "Waiting for the target to appear in the DAST catalogue.",
  BINDING_REVIEW_REQUIRED: "Not bound to this project: the published target differs from the approved launch settings. Bind it under Project bindings.",
  AUTHORITY_REVOKED: "Not sent: the author of this request can no longer change the project.",
  INTEGRATION_UNAVAILABLE: "The DAST integration is unavailable.",
  INTEGRATION_NOT_READY: "The DAST integration is not ready yet.",
  ACTION_UNAVAILABLE: "DAST no longer offers this action. Check the latest version and try again.",
  PROVIDER_CONTRACT_INVALID: "DAST sent an answer this version of AIST cannot read.",
  INTERNAL_DELIVERY_ERROR: "AIST could not deliver the request. It will try again.",
};

/** A code without a text of its own is shown as it is: it may be the only thing DAST said. */
export function onboardingErrorText(code: string): string {
  return ONBOARDING_ERROR_TEXT[code] ?? code;
}

/** The action that removes a task, rather than one the conversation offers. */
export const DELETE_ACTION = "delete";

/**
 * An earlier DAST names no status and places nothing: its proposal then opens in one tab, with the decisions it asks for
 * beside every tab, and its chat has a status only for work under way.
 */
export function placedOnboardingDocument(document: OnboardingDocument): OnboardingDocument {
  if (document.status) return document;
  return {
    ...document,
    status: "DAST is working",
    blocks: document.blocks.map((block) => block.kind === ONBOARDING_KIND.CONVERSATION || block.kind === ONBOARDING_KIND.NOTICE
      ? block : { ...block, tab: "Overview" }),
    actions: document.actions.map((action) => ({ ...action, prominent: action.prominent || (action.transport !== "file" && Boolean(action.confirmation)) })),
  };
}

export function unsupportedOnboardingRequirements(document: OnboardingDocument): string[] {
  return [...new Set([
    ...(document.contract_version === 1 ? [] : [`contract:${document.contract_version}`]),
    ...document.required_renderers.filter((kind) => !ONBOARDING_RENDERERS.has(kind)),
    ...document.blocks.filter((block) => block.required && !ONBOARDING_RENDERERS.has(block.kind)).map((block) => block.kind),
    ...document.actions.filter((action) => action.transport && !["json", "file", "multipart"].includes(action.transport))
      .map((action) => `transport:${action.transport}`),
  ])];
}

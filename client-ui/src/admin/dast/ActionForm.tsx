import { Alert, Button, Collapse, Space } from "antd";
import { applyPatch, compare } from "fast-json-patch";
import { useId, useState } from "react";
import SchemaForm, { schemaFormDefaults } from "../../components/SchemaForm";
import type { OnboardingAction } from "../../lib/dastOnboarding";
import { Attachment, DraftAttachments, type DraftAttachment } from "./attachment";
import type { SendAction } from "./delivery";
import { useSubmission } from "./submission";

type Values = Record<string, unknown>;
type Edited = { baseline: Values; values: Values };
/** What the operator typed, over the defaults DAST offered; `conflict` holds edits that no longer apply cleanly. */
type Draft = Edited & { schema: string; conflict?: Edited };

function replay(edited: Edited, baseline: Values, strict: boolean): Values {
  return applyPatch(baseline, compare(edited.baseline, edited.values, strict), true, false).newDocument;
}

function draftFor(action: OnboardingAction, schema: string, previous?: Draft): Draft {
  const baseline = schemaFormDefaults(action.form_schema);
  if (!previous || action.confirmation) return { schema, baseline, values: baseline };
  const edited = previous.conflict ?? previous;
  try {
    return { schema, baseline, values: replay(edited, baseline, true) };
  } catch {
    return { schema, baseline, values: baseline, conflict: { baseline: edited.baseline, values: edited.values } };
  }
}

type ActionProps = { action: OnboardingAction; digest: string; disabled: boolean; send: SendAction };

/** One action of the document: a file goes through the upload dialog, everything else through a plain form. */
export function Action(props: ActionProps) {
  const [open, setOpen] = useState(false);
  return props.action.transport === "file"
    ? <Attachment {...props} open={open} onOpenChange={setOpen} />
    : <ActionForm {...props} />;
}

function ActionForm({ action, digest, disabled, send }: ActionProps) {
  const id = useId();
  const schema = JSON.stringify(action.form_schema);
  const [draft, setDraft] = useState(() => draftFor(action, schema));
  const [attachments, setAttachments] = useState<DraftAttachment[]>([]);
  const { ready, pending, showErrors, error, setError, submit, confirmation } = useSubmission(action, digest, disabled, send);
  if (draft.schema !== schema) setDraft(draftFor(action, schema, draft));

  const input = action.file_input;
  const blocked = !ready || Boolean(draft.conflict);
  const submitDraft = async () => {
    if (blocked) return;
    const values = input
      ? { ...draft.values, [input.field]: attachments.map((item) => item.values) }
      : draft.values;
    if (!await submit(values, action.transport === "multipart" ? attachments.map((item) => item.file) : undefined)) return;
    setAttachments([]);
    setDraft((current) => ({ ...current, baseline: values, values }));
  };
  const resolve = (values: Values) => {
    setDraft({ schema, baseline: draft.baseline, values });
    setError("");
  };
  const keepEdits = () => {
    try {
      resolve(replay(draft.conflict!, draft.baseline, false));
    } catch {
      setError("DAST removed or changed an edited field. Use the latest values and re-enter the applicable changes.");
    }
  };

  const form = (
    <Space direction="vertical" className="dast-action">
      <form id={id} noValidate onSubmit={(event) => { event.preventDefault(); void submitDraft(); }}>
        {action.input_key !== "" && <SchemaForm
          schema={action.form_schema}
          uiSchema={input ? { ...action.ui_schema, [input.field]: { "ui:widget": "hidden" } } : action.ui_schema}
          formData={draft.values}
          presentation="admin"
          tagName="div"
          disabled={disabled || pending}
          liveValidate={showErrors}
          onChange={(event) => setDraft((current) => ({ ...current, values: event.formData ?? {} }))}
          onSubmit={() => {}}
        />}
      </form>
      {input && (
        <DraftAttachments
          action={{
            ...action,
            label: input.label,
            transport: "file",
            file_name_field: input.file_name_field,
            form_schema: {
              ...(action.form_schema.properties?.[input.field] as { items?: object })?.items,
              $defs: action.form_schema.$defs,
              definitions: action.form_schema.definitions,
            },
            ui_schema: action.ui_schema[input.field]?.items ?? {},
          }}
          digest={digest}
          disabled={disabled || pending || Boolean(draft.conflict)}
          items={attachments}
          onChange={setAttachments}
        />
      )}
      {draft.conflict && (
        <Alert
          type="warning"
          showIcon
          message="DAST changed a field you edited. Choose which values to keep before sending."
          action={
            <Space wrap>
              <Button onClick={() => resolve(draft.baseline)}>Use latest DAST values</Button>
              <Button onClick={keepEdits}>Keep my edited fields</Button>
            </Space>
          }
        />
      )}
      {error && <Alert type="error" showIcon message={error} />}
      <div className="dast-action-submit">
        {confirmation}
        <Button
          type={action.prominent || !action.confirmation ? "primary" : "default"}
          loading={pending}
          disabled={blocked}
          htmlType="submit"
          form={id}
        >
          {action.label}
        </Button>
      </div>
    </Space>
  );
  return action.collapsed
    ? <Collapse ghost items={[{ key: action.id, label: action.label, children: form }]} />
    : form;
}

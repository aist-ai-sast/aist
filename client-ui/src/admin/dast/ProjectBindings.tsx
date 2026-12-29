import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Alert, Button, Card, Checkbox, Flex, Select, Space, Typography } from "antd";
import { useEffect, useState } from "react";
import SchemaForm, { schemaFormDefaults, schemaFormErrors } from "../../components/SchemaForm";
import { fetchJson, toUserMessage } from "../../lib/api";
import { targetRequiresSourceRepository } from "../../lib/dast";
import type { DastProjectBinding, DastTarget } from "../../lib/queries";
import { newRequestId } from "../../lib/requestId";
import { InnerModal } from "./InnerModal";

/** What an editor was opened on; `opened` tells two openings apart. */
type Editing = { opened: string; targets: DastTarget[]; binding?: DastProjectBinding };

function targetName(target: DastTarget): string {
  return target.display_name || target.provider_id;
}

function BindingForm({ editing: { targets, binding }, url, disabled, onSaving, onSaved }: {
  editing: Editing;
  url: string;
  disabled: boolean;
  onSaving: (saving: boolean) => void;
  onSaved: () => void;
}) {
  const available = targets.filter((item) => item.is_available);
  const initial = (item?: DastTarget) => ({
    target: item,
    source: binding?.target.id === item?.id ? binding?.source_repo_key : item?.repository_keys[0],
    values: item ? schemaFormDefaults(item.parameter_schema,
      binding?.target.id === item.id ? binding.parameter_snapshot : item.provider_defaults) : {},
  });
  const [draft, setDraft] = useState(() =>
    initial(binding ? available.find((item) => item.id === binding.target.id) : available[0]));
  const [enabled, setEnabled] = useState(binding?.enabled ?? true);
  const [showErrors, setShowErrors] = useState(false);
  const { target, source, values } = draft;
  const save = useMutation({
    mutationFn: async (item: DastTarget) => {
      const errors = schemaFormErrors(item.parameter_schema, values);
      setShowErrors(errors.length > 0);
      if (errors.length) throw new Error(errors.map((error) => error.stack).join(" "));
      await fetchJson(url, {
        method: "POST",
        body: JSON.stringify({
          target_id: item.id,
          capability_revision: item.capability_revision,
          schema_digest: item.schema_digest,
          source_repo_key: targetRequiresSourceRepository(item) ? source : "",
          enabled,
          parameter_snapshot: values,
        }),
      });
    },
    onMutate: () => onSaving(true),
    onSuccess: onSaved,
    onSettled: () => onSaving(false),
  });
  const locked = disabled || save.isPending;
  return (
    <form noValidate className="dast-binding-form" onSubmit={(event) => {
      event.preventDefault();
      if (target && !locked) save.mutate(target);
    }}>
      {!target && <Alert type="info" showIcon message="No target is available for binding now." />}
      {/* An existing binding cannot be moved to another target by editing it. */}
      <label>DAST target
        <Select aria-label="DAST target" value={target?.id} disabled={locked || Boolean(binding)}
          options={available.map((item) => ({ value: item.id, label: targetName(item) }))}
          onChange={(id) => setDraft(initial(available.find((item) => item.id === id)))} />
      </label>
      {target && targetRequiresSourceRepository(target) && (
        <label>Source repository
          <Select aria-label="Source repository" value={source} disabled={locked}
            options={target.repository_keys.map((key) => ({ value: key, label: key }))}
            onChange={(key) => setDraft({ ...draft, source: key })} />
        </label>
      )}
      <Checkbox checked={enabled} disabled={locked} onChange={(event) => setEnabled(event.target.checked)}>Binding enabled</Checkbox>
      {target && (
        <SchemaForm key={target.id} schema={target.parameter_schema} formData={values} tagName="div"
          disabled={locked} liveValidate={showErrors} onSubmit={() => {}}
          onChange={(event) => setDraft((current) => ({ ...current, values: event.formData ?? {} }))} />
      )}
      {save.error && <Alert type="error" showIcon message={toUserMessage(save.error)} />}
      <Button type="primary" htmlType="submit" disabled={locked || !target}>Save binding</Button>
    </form>
  );
}

export function ProjectBindings({ project, routes, shown, revision }: {
  project: { projectId: number; organizationId: number };
  routes: DOMStringMap;
  shown: boolean;
  /** Changes when onboarding created a binding. */
  revision: string;
}) {
  const client = useQueryClient();
  const url = routes.bindingsUrl!.replace("/0/", `/${project.projectId}/`);
  const queryKey = ["dast-project-bindings", project.projectId];
  const [removing, setRemoving] = useState<DastProjectBinding>();
  const [saving, setSaving] = useState(false);
  const list = useQuery({ queryKey, queryFn: () => fetchJson<DastProjectBinding[]>(url), enabled: shown });
  const refresh = () => client.invalidateQueries({ queryKey });
  useEffect(() => void client.invalidateQueries({ queryKey: ["dast-project-bindings"] }), [client, revision]);
  const edit = useMutation({
    mutationFn: async (id?: number): Promise<Editing> => {
      const [targets, bindings] = await Promise.all([
        fetchJson<DastTarget[]>(routes.catalogUrl!.replace("/0/", `/${project.organizationId}/`)),
        id === undefined ? [] : fetchJson<DastProjectBinding[]>(url),
      ]);
      const binding = bindings.find((item) => item.id === id);
      if (id !== undefined && !binding) {
        void refresh();
        throw new Error("This binding was removed.");
      }
      return { opened: newRequestId(), targets, binding };
    },
  });
  const remove = useMutation({
    mutationFn: (id: number) => fetchJson(routes.bindingDetailUrl!.replace("/0/", `/${id}/`), { method: "DELETE" }),
    onSuccess: () => {
      edit.reset();
      return refresh();
    },
  });
  // Only the editor opened last, and only once its own data arrived.
  const editing = edit.data;
  const busy = saving || remove.isPending;
  const failure = remove.error ?? edit.error ?? list.error;
  const open = (id?: number) => {
    remove.reset();
    edit.mutate(id);
  };
  return (
    <section className="dast-bindings" hidden={!shown}>
      <Flex vertical gap={14}>
        <Typography.Title level={4}>Project DAST bindings</Typography.Title>
        {failure && <Alert type="error" showIcon message={toUserMessage(failure)} />}
        {list.data?.length === 0 && <Typography.Text type="secondary">No targets bound to this project yet.</Typography.Text>}
        {list.data?.map((binding) => (
          <Card key={binding.id} size="small" className="dast-binding" title={targetName(binding.target)}
            extra={<Space>
              <Button disabled={busy} onClick={() => open(binding.id)}>Edit binding</Button>
              <Button danger disabled={busy} onClick={() => setRemoving(binding)}>Remove binding</Button>
            </Space>}>
            {binding.readiness.ready ? "Ready to launch" : binding.readiness.issues.map((issue) => issue.detail).join("; ")}
          </Card>
        ))}
        <div><Button disabled={busy} onClick={() => open()}>Bind existing target</Button></div>
        {editing && (
          <BindingForm key={editing.opened} editing={editing} url={url} disabled={busy} onSaving={setSaving}
            onSaved={() => { edit.reset(); void refresh(); }} />
        )}
      </Flex>
      <InnerModal open={Boolean(removing)} title="Remove this binding?" okText="Remove binding" cancelText="Keep binding"
        okButtonProps={{ danger: true }} onDismiss={() => setRemoving(undefined)}
        onOk={() => {
          if (removing) remove.mutate(removing.id);
          setRemoving(undefined);
        }}>
        <p>{removing && `This project can no longer launch ${targetName(removing.target)}. The target itself stays.`}</p>
      </InnerModal>
    </section>
  );
}

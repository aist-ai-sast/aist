import React, { useEffect, useState } from "react";
import {
  Alert,
  Button,
  Form,
  Input,
  InputNumber,
  Modal,
  Select,
  Space,
  Switch,
} from "antd";
import { Icon } from "./ItemDrawer.jsx";

export function CommandModal({ run, command, onClose, onSubmit }) {
  const [form] = Form.useForm(),
    [pending, setPending] = useState(false),
    [error, setError] = useState("");
  useEffect(() => {
    setError("");
    form.resetFields();
    if (command)
      form.setFields(
        command.action.fields
          .filter((field) => !field.read_only)
          .map((field) => ({
            name: field.name,
            value:
              field.type === "enum" && Array.isArray(field.value)
                ? undefined
                : field.value,
            touched: false,
          })),
      );
  }, [command, form]);
  if (!command) return null;
  const { action } = command;
  const meta = run.descriptor.action_catalog[action.name] || {};
  const unsupported = action.fields.some(
    (field) => field.required && !field.read_only && !field.renderable,
  );
  const submit = async (values) => {
    if (pending || unsupported) return;
    setPending(true);
    setError("");
    try {
      await onSubmit(
        action.name,
        command.itemId,
        Object.fromEntries(
          action.fields
            .filter(
              (field) =>
                !field.read_only &&
                field.renderable &&
                (field.required || form.isFieldTouched(field.name)),
            )
            .map((field) => [field.name, values[field.name]]),
        ),
        command.revision,
        command.requestId,
      );
      onClose();
    } catch (cause) {
      setError(
        cause instanceof Error
          ? cause.message
          : "Delivery is unconfirmed. Your input has been preserved.",
      );
    } finally {
      setPending(false);
    }
  };
  return (
    <Modal
      open
      rootClassName="aist-queue-overlay"
      title={
        <Space>
          <Icon name={meta.icon} />
          {meta.verb || meta.title || action.name}
        </Space>
      }
      width={680}
      onCancel={() => {
        if (!pending) onClose();
      }}
      closable={!pending}
      maskClosable={!pending}
      keyboard={!pending}
      footer={
        <Space wrap>
          <Button disabled={pending} onClick={onClose}>
            Close
          </Button>
          <Button
            type="primary"
            aria-label={meta.verb || action.name}
            danger={meta.danger}
            loading={pending}
            disabled={unsupported}
            onClick={() => form.submit()}
          >
            {meta.verb || action.name}
          </Button>
        </Space>
      }
    >
      {meta.effect && (
        <Alert
          showIcon
          type={meta.danger ? "warning" : "info"}
          message={meta.effect}
        />
      )}
      <p className="muted command-fixture">
        Revision {command.revision}
        {command.itemId ? " · " + command.itemId : ""}
      </p>
      {error && <Alert showIcon type="error" message={error} />}
      {unsupported && (
        <Alert
          showIcon
          type="warning"
          message="DAST requires a field that this interface does not yet support."
        />
      )}
      <Form form={form} layout="vertical" disabled={pending} onFinish={submit}>
        {action.fields.map((field) => {
          const name =
            field.label ||
            field.name
              .replaceAll("_", " ")
              .replace(/^./, (letter) => letter.toUpperCase());
          const options = field.values?.length
            ? field.values
            : run.descriptor.enums?.[field.values_from] || [];
          if (field.read_only || !field.renderable)
            return (
              <Form.Item key={field.name} label={name} extra={field.help}>
                <div className="readonly-field">
                  {typeof field.value === "object"
                    ? JSON.stringify(field.value)
                    : String(field.value ?? "—")}
                </div>
              </Form.Item>
            );
          return (
            <Form.Item
              key={field.name}
              name={field.name}
              label={name}
              extra={
                <>
                  {field.help}
                  {field.type === "enum" && Array.isArray(field.value) && (
                    <div>
                      Current value:{" "}
                      {field.value.length ? field.value.join(", ") : "—"}
                    </div>
                  )}
                </>
              }
              valuePropName={field.type === "bool" ? "checked" : "value"}
              rules={[
                {
                  required: field.required,
                  message: "Enter " + name,
                },
                ...(field.max_length && field.type === "text"
                  ? [
                      {
                        max: field.max_length,
                        message: "Maximum " + field.max_length + " characters",
                      },
                    ]
                  : []),
              ]}
            >
              {field.type === "enum" ? (
                <Select
                  allowClear={!field.required}
                  showSearch
                  optionFilterProp="label"
                  options={options.map((option) => ({
                    value: option.id,
                    label: option.title || option.id,
                  }))}
                />
              ) : field.type === "bool" ? (
                <Switch />
              ) : field.type === "int" ? (
                <InputNumber style={{ width: "100%" }} />
              ) : field.max_length > 200 ? (
                <Input.TextArea
                  autoSize={{ minRows: 3, maxRows: 8 }}
                  maxLength={field.max_length}
                />
              ) : (
                <Input maxLength={field.max_length || undefined} />
              )}
            </Form.Item>
          );
        })}
      </Form>
    </Modal>
  );
}

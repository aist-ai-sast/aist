import { Templates, Widgets } from "@rjsf/antd";
import {
  ariaDescribedByIds,
  enumOptionsIndexForValue,
  enumOptionsValueForIndex,
  type ObjectFieldTemplateProps,
  type WidgetProps,
} from "@rjsf/utils";
import { InboxOutlined, UploadOutlined } from "@ant-design/icons";
import {
  Alert,
  Button,
  Checkbox,
  Collapse,
  Modal,
  Radio,
  Space,
  Upload,
  type UploadFile,
} from "antd";
import { useEffect, useRef, useState } from "react";
import { createRoot, type Root } from "react-dom/client";
import SchemaForm, {
  schemaFormDefaults,
  schemaFormErrors,
} from "../../components/SchemaForm";
import type { OnboardingAction } from "../../lib/dastOnboarding";
import { AdminTheme } from "../shared/AdminTheme";
import type { SendAction } from "./document";

function AttachmentChoice(props: WidgetProps) {
  const options = props.options.enumOptions ?? [];
  if (
    !props.required ||
    props.multiple ||
    options.length < 2 ||
    options.length > 6
  )
    return <Widgets.SelectWidget {...props} />;
  return (
    <Radio.Group
      id={props.id}
      name={props.id}
      className="dast-attachment-kinds"
      optionType="button"
      value={enumOptionsIndexForValue(props.value, options)}
      disabled={props.disabled || props.readonly}
      aria-describedby={ariaDescribedByIds(props.id)}
      onChange={(event) =>
        props.onChange(enumOptionsValueForIndex(event.target.value, options))
      }
      options={options.map((option, index) => ({
        label: option.label,
        value: String(index),
        disabled: props.options.enumDisabled?.includes(option.value),
      }))}
    />
  );
}

const ObjectTemplate = Templates.ObjectFieldTemplate!;

function AttachmentFields(props: ObjectFieldTemplateProps) {
  const { upload, fileNameField } = props.formContext;
  const primary = props.properties.filter(
    (property) =>
      props.schema.required?.includes(property.name) &&
      property.name !== fileNameField,
  );
  const fileName = props.properties.filter(
    (property) => property.name === fileNameField,
  );
  const optional = props.properties.filter(
    (property) =>
      !props.schema.required?.includes(property.name) &&
      property.name !== fileNameField,
  );
  return (
    <>
      <ObjectTemplate {...props} title="" properties={primary} />
      {upload}
      {fileName.map((property) => property.content)}
      {optional.length > 0 && (
        <Collapse
          ghost
          items={[
            {
              key: "optional",
              label: "Additional options",
              children: <>{optional.map((property) => property.content)}</>,
            },
          ]}
        />
      )}
    </>
  );
}

const attachmentWidgets = { SelectWidget: AttachmentChoice };

function Attachment({
  action,
  digest,
  disabled,
  send,
  requestOpen,
  hint = "The file is sent only when you confirm.",
}: {
  action: OnboardingAction;
  digest: string;
  disabled: boolean;
  send: SendAction;
  requestOpen: number;
  hint?: string;
}) {
  const host = useRef<HTMLDivElement>(null);
  const [opened, setOpened] = useState(0);
  const [closed, setClosed] = useState(0);
  const [files, setFiles] = useState<UploadFile[]>([]);
  const [values, setValues] = useState(() =>
    schemaFormDefaults(action.form_schema),
  );
  const [confirmed, setConfirmed] = useState(false);
  const [showErrors, setShowErrors] = useState(false);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  const schemaKey = JSON.stringify([
    action.form_schema,
    action.ui_schema,
    action.file_name_field,
  ]);
  const previousSchema = useRef(schemaKey);
  useEffect(() => {
    if (previousSchema.current === schemaKey) return;
    previousSchema.current = schemaKey;
    setConfirmed(false);
    setShowErrors(true);
    setError(
      "DAST updated this form. Your file and input are retained; check the fields before sending.",
    );
  }, [schemaKey]);
  useEffect(() => {
    setConfirmed(false);
  }, [digest]);
  const open = opened > closed || requestOpen > closed;
  const close = () => {
    if (!pending) setClosed(Math.max(opened, requestOpen));
  };
  useEffect(() => {
    if (!open) return;
    const dialog = host.current?.closest("dialog");
    const dismissInner = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      event.preventDefault();
      event.stopPropagation();
      if (!pending) setClosed(Math.max(opened, requestOpen));
    };
    dialog?.addEventListener("keydown", dismissInner, true);
    return () => dialog?.removeEventListener("keydown", dismissInner, true);
  }, [open, pending, opened, requestOpen]);
  const submit = async () => {
    if (disabled || pending || (action.confirmation && !confirmed)) return;
    const file = files[0]?.originFileObj;
    if (!file) return;
    setShowErrors(true);
    const errors = schemaFormErrors(
      action.form_schema,
      values,
      action.ui_schema,
    );
    if (errors.length) {
      setError(errors.map((item) => item.stack).join(" "));
      return;
    }
    setPending(true);
    setError("");
    try {
      await send(action, values, file);
      setClosed(Math.max(opened, requestOpen));
      setFiles([]);
      setConfirmed(false);
      setShowErrors(false);
      setValues(schemaFormDefaults(action.form_schema));
    } catch (cause) {
      setError(
        cause instanceof Error
          ? cause.message
          : "Could not confirm delivery. Your file is retained.",
      );
    } finally {
      setPending(false);
    }
  };
  return (
    <AdminTheme>
      <div ref={host}>
        <Button
          aria-label={action.label}
          icon={<UploadOutlined aria-hidden="true" />}
          disabled={disabled || pending}
          onClick={() => setOpened(Math.max(opened, closed, requestOpen) + 1)}
        >
          {action.label}
        </Button>
        <Modal
          open={open}
          getContainer={false}
          title={
            <Space>
              <UploadOutlined />
              {action.label}
            </Space>
          }
          width={620}
          onCancel={close}
          closable={!pending}
          maskClosable={!pending}
          keyboard={!pending}
          footer={
            <Space wrap>
              <Button onClick={close} disabled={pending}>
                Cancel
              </Button>
              <Button
                aria-label={action.label}
                type="primary"
                icon={<UploadOutlined aria-hidden="true" />}
                loading={pending}
                disabled={
                  disabled ||
                  !files.length ||
                  Boolean(action.confirmation && !confirmed)
                }
                onClick={() => void submit()}
              >
                {action.label}
              </Button>
            </Space>
          }
        >
          {error && <Alert type="error" showIcon message={error} />}
          <SchemaForm
            schema={action.form_schema}
            uiSchema={{
              ...action.ui_schema,
              "ui:ObjectFieldTemplate": AttachmentFields,
              ...(action.file_name_field && !files.length
                ? {
                    [action.file_name_field]: {
                      ...action.ui_schema[action.file_name_field],
                      "ui:widget": "hidden",
                    },
                  }
                : {}),
            }}
            widgetsOverride={attachmentWidgets}
            formContext={{
              fileNameField: action.file_name_field,
              upload: (
                <Upload.Dragger
                  multiple={false}
                  maxCount={1}
                  fileList={files}
                  disabled={pending || disabled}
                  beforeUpload={() => false}
                  onChange={({ fileList }) => {
                    const next = fileList.slice(-1);
                    setFiles(next);
                    if (action.file_name_field)
                      setValues((current) => ({
                        ...current,
                        [action.file_name_field!]: next[0]?.name ?? "",
                      }));
                  }}
                >
                  <p className="ant-upload-drag-icon">
                    <InboxOutlined />
                  </p>
                  <p className="ant-upload-text">
                    Drag a file here or click to choose
                  </p>
                  <p className="ant-upload-hint">{hint}</p>
                </Upload.Dragger>
              ),
            }}
            formData={values}
            onChange={(event) => setValues(event.formData ?? {})}
            onSubmit={() => {}}
            tagName="div"
            presentation="admin"
            disabled={pending || disabled}
            liveValidate={showErrors}
          />
          {action.confirmation && (
            <Checkbox
              checked={confirmed}
              disabled={pending || disabled}
              onChange={(event) => setConfirmed(event.target.checked)}
            >
              {action.confirmation}
            </Checkbox>
          )}
        </Modal>
      </div>
    </AdminTheme>
  );
}

export type DraftAttachment = { file: File; values: Record<string, unknown> };

export function DraftAttachments({
  action,
  digest,
  disabled,
  items,
  onChange,
}: {
  action: OnboardingAction;
  digest: string;
  disabled: boolean;
  items: DraftAttachment[];
  onChange: (items: DraftAttachment[]) => void;
}) {
  return (
    <AdminTheme>
      <div className="dast-attachment">
        <Attachment
          action={action}
          digest={digest}
          disabled={disabled}
          requestOpen={0}
          hint="Files stay in this form until you submit it."
          send={async (_action, values, file) => {
            if (file instanceof File) onChange([...items, { values, file }]);
          }}
        />
        <Upload
          disabled={disabled}
          fileList={items.map((item, index) => ({
            uid: String(index),
            name: String(
              item.values[action.file_name_field || ""] || item.file.name,
            ),
          }))}
          onRemove={(file) => {
            onChange(
              items.filter((_item, index) => String(index) !== file.uid),
            );
            return true;
          }}
        />
      </div>
    </AdminTheme>
  );
}

export class AttachmentForm {
  readonly root = document.createElement("section");
  readonly schemaKey: string;
  private react: Root;
  private disabled = false;
  private digest = "";
  private requestOpen = 0;
  constructor(
    public action: OnboardingAction,
    private send: SendAction,
    signature: string,
  ) {
    this.schemaKey = signature;
    this.root.className = "dast-action dast-attachment";
    this.root.dataset.action = action.id;
    this.react = createRoot(this.root);
    this.render();
  }
  private render() {
    this.react.render(
      <Attachment
        action={this.action}
        digest={this.digest}
        disabled={this.disabled}
        send={this.send}
        requestOpen={this.requestOpen}
      />,
    );
  }
  update(action: OnboardingAction, digest: string, disabled: boolean) {
    this.action = action;
    this.digest = digest;
    this.disabled = disabled;
    this.render();
  }
  open() {
    this.requestOpen = Date.now();
    this.render();
  }
  draft() {
    return undefined;
  }
  destroy() {
    this.react.unmount();
    this.root.remove();
  }
}

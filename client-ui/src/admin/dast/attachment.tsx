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
  Collapse,
  Radio,
  Space,
  Upload,
  type UploadFile,
} from "antd";
import { useEffect, useRef, useState } from "react";
import SchemaForm, { schemaFormDefaults } from "../../components/SchemaForm";
import type { OnboardingAction } from "../../lib/dastOnboarding";
import type { SendAction } from "./delivery";
import { InnerModal } from "./InnerModal";
import { useSubmission } from "./submission";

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

export function Attachment({
  action,
  digest,
  disabled,
  send,
  open,
  onOpenChange,
  hint = "The file is sent only when you confirm.",
}: {
  action: OnboardingAction;
  digest: string;
  disabled: boolean;
  send: SendAction;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  hint?: string;
}) {
  const [files, setFiles] = useState<UploadFile[]>([]);
  const [values, setValues] = useState(() =>
    schemaFormDefaults(action.form_schema),
  );
  const { ready, pending, showErrors, error, review, submit, confirmation } = useSubmission(action, digest, disabled, send);
  const schemaKey = JSON.stringify([
    action.form_schema,
    action.ui_schema,
    action.file_name_field,
  ]);
  const previousSchema = useRef(schemaKey);
  useEffect(() => {
    if (previousSchema.current === schemaKey) return;
    previousSchema.current = schemaKey;
    review(
      "DAST updated this form. Your file and input are retained; check the fields before sending.",
    );
  }, [schemaKey]);
  const close = () => onOpenChange(false);
  const attach = async () => {
    const file = files[0]?.originFileObj;
    if (!file || !await submit(values, file)) return;
    close();
    setFiles([]);
    setValues(schemaFormDefaults(action.form_schema));
  };
  return (
      <div className="dast-attachment">
        <Button
          aria-label={action.label}
          icon={<UploadOutlined aria-hidden="true" />}
          disabled={disabled || pending}
          onClick={() => onOpenChange(true)}
        >
          {action.label}
        </Button>
        <InnerModal
          open={open}
          dismissable={!pending}
          onDismiss={close}
          title={
            <Space>
              <UploadOutlined />
              {action.label}
            </Space>
          }
          width={620}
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
                disabled={!ready || !files.length}
                onClick={() => void attach()}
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
          {confirmation}
        </InnerModal>
      </div>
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
  const [open, setOpen] = useState(false);
  return (
      <div>
        <Attachment
          action={action}
          digest={digest}
          disabled={disabled}
          open={open}
          onOpenChange={setOpen}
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
  );
}

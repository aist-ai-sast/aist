import AntForm, { Templates as antTemplates } from "@rjsf/antd";
import Form, { type IChangeEvent } from "@rjsf/core";
import { getDefaultFormState, TranslatableString } from "@rjsf/utils";
import type {
  DescriptionFieldProps,
  FieldTemplateProps,
  IconButtonProps,
  RJSFSchema,
  RJSFValidationError,
  RegistryWidgetsType,
  TitleFieldProps,
  TemplatesType,
  UiSchema,
  WidgetProps,
} from "@rjsf/utils";
import validator, { customizeValidator } from "@rjsf/validator-ajv8";
import Ajv2020 from "ajv/dist/2020";
import { useId, type ReactNode, type ComponentType } from "react";

import Checkbox from "./Checkbox";
import SelectField from "./SelectField";
import TextInput from "./TextInput";

/**
 * Shared provider-schema rendering, defaults and validation.
 * Portal fields use the application's widgets; admin fields use the library's Ant Design theme.
 */

function humanize(value: string): string {
  const spaced = value.replace(/[_-]+/g, " ").replace(/([a-z\d])([A-Z])/g, "$1 $2").trim();
  return spaced ? spaced.charAt(0).toUpperCase() + spaced.slice(1) : value;
}

function fieldLabel({ label, schema, name }: Pick<WidgetProps, "label" | "schema" | "name">): string {
  const title = typeof schema.title === "string" ? schema.title.trim() : "";
  return title || humanize(label || name || "");
}

function FieldLabel({ htmlFor, text, children }: { htmlFor: string; text: string; children: ReactNode }) {
  return (
    <div>
      <label htmlFor={htmlFor} className="text-xs text-slate-400">
        {text}
      </label>
      <div className="mt-2">{children}</div>
    </div>
  );
}

function SchemaTextWidget(props: WidgetProps) {
  const { id, value, required, disabled, readonly, onChange, onBlur, onFocus, schema, placeholder } = props;
  const isNumeric = schema.type === "number" || schema.type === "integer";
  return (
    <FieldLabel htmlFor={id} text={fieldLabel(props)}>
      <TextInput
        id={id}
        type={isNumeric ? "number" : "text"}
        value={value ?? ""}
        required={required}
        disabled={disabled || readonly}
        placeholder={placeholder}
        onChange={(event) => {
          const raw = event.target.value;
          if (raw === "") {
            onChange(undefined);
            return;
          }
          onChange(isNumeric ? Number(raw) : raw);
        }}
        onBlur={(event) => onBlur?.(id, event.target.value)}
        onFocus={(event) => onFocus?.(id, event.target.value)}
      />
    </FieldLabel>
  );
}

function SchemaTextareaWidget(props: WidgetProps) {
  const { id, value, required, disabled, readonly, onChange, placeholder } = props;
  return (
    <FieldLabel htmlFor={id} text={fieldLabel(props)}>
      <textarea
        id={id}
        rows={4}
        value={value ?? ""}
        required={required}
        disabled={disabled || readonly}
        placeholder={placeholder}
        onChange={(event) => onChange(event.target.value === "" ? undefined : event.target.value)}
        className="w-full rounded-xl border border-night-500 bg-night-600 px-3 py-2 text-sm text-white placeholder:text-slate-400 outline-none transition focus:outline-none focus:border-brand-600/70"
      />
    </FieldLabel>
  );
}

function SchemaSelectWidget(props: WidgetProps) {
  const { value, disabled, readonly, onChange, options, placeholder } = props;
  const enumOptions = (options.enumOptions ?? []) as Array<{ value: unknown; label: string }>;
  return (
    <SelectField
      label={fieldLabel(props)}
      value={value === undefined || value === null ? "" : String(value)}
      disabled={disabled || readonly}
      placeholder={placeholder || "Select"}
      onChange={(next) => {
        const match = enumOptions.find((option) => String(option.value) === next);
        onChange(match ? match.value : next);
      }}
      options={enumOptions.map((option) => ({
        value: String(option.value),
        // A provider that gives no oneOf/enumNames title leaves us the raw value; show it
        // the way every other option in the app reads rather than as a bare identifier.
        label: option.label && option.label !== String(option.value) ? option.label : humanize(String(option.value)),
      }))}
    />
  );
}

function SchemaCheckboxWidget(props: WidgetProps) {
  const { id, value, disabled, readonly, onChange } = props;
  return (
    <Checkbox
      id={id}
      label={fieldLabel(props)}
      checked={Boolean(value)}
      disabled={disabled || readonly}
      onChange={(event) => onChange(event.target.checked)}
    />
  );
}

const widgets: RegistryWidgetsType = {
  TextWidget: SchemaTextWidget,
  TextareaWidget: SchemaTextareaWidget,
  SelectWidget: SchemaSelectWidget,
  CheckboxWidget: SchemaCheckboxWidget,
};

function SchemaFieldTemplate({ children, rawDescription, rawErrors }: FieldTemplateProps) {
  return (
    <div className="space-y-1">
      {children}
      {rawDescription ? <p className="text-xs text-slate-400">{rawDescription}</p> : null}
      {rawErrors?.length ? (
        <ul className="space-y-0.5">
          {rawErrors.map((error) => (
            <li key={error} className="text-xs text-danger-400">
              {error}
            </li>
          ))}
        </ul>
      ) : null}
    </div>
  );
}

function SchemaDescriptionTemplate({ description }: DescriptionFieldProps) {
  return description ? <p className="text-xs text-slate-400">{description}</p> : null;
}

function SchemaTitleTemplate({ title }: TitleFieldProps) {
  return title ? <span className="text-xs font-medium text-slate-300">{humanize(title)}</span> : null;
}

function arrayButton(label: TranslatableString) {
  return function SchemaArrayButton({ onClick, disabled, registry }: IconButtonProps) {
    return <button type="button" onClick={onClick} disabled={disabled}
      className="my-2 mr-2 rounded-lg border border-night-500 px-3 py-1.5 text-xs text-slate-200 hover:bg-night-500 disabled:opacity-40">
      {registry.translateString(label)}
    </button>;
  };
}

const templates = {
  FieldTemplate: SchemaFieldTemplate,
  DescriptionFieldTemplate: SchemaDescriptionTemplate,
  TitleFieldTemplate: SchemaTitleTemplate,
  ButtonTemplates: {
    AddButton: arrayButton(TranslatableString.AddButton),
    RemoveButton: arrayButton(TranslatableString.RemoveButton),
    CopyButton: arrayButton(TranslatableString.CopyButton),
    MoveUpButton: arrayButton(TranslatableString.MoveUpButton),
    MoveDownButton: arrayButton(TranslatableString.MoveDownButton),
  },
};

const adminTemplates = {
  ButtonTemplates: Object.fromEntries([
    ["AddButton", TranslatableString.AddItemButton],
    ["RemoveButton", TranslatableString.RemoveButton],
    ["CopyButton", TranslatableString.CopyButton],
    ["MoveUpButton", TranslatableString.MoveUpButton],
    ["MoveDownButton", TranslatableString.MoveDownButton],
  ].map(([key, label]) => {
    const Button = antTemplates.ButtonTemplates![key as keyof NonNullable<typeof antTemplates.ButtonTemplates>] as ComponentType<IconButtonProps>;
    return [key, (props: IconButtonProps) => <Button {...props} aria-label={props.registry.translateString(label as TranslatableString)} />];
  })),
};

type SchemaFormProps = {
  schema: RJSFSchema;
  formData: Record<string, unknown>;
  onChange: (event: IChangeEvent<Record<string, unknown>>) => void;
  onSubmit: (event: IChangeEvent<Record<string, unknown>>) => void;
  formKey?: string;
  children?: ReactNode;
  uiSchema?: UiSchema;
  disabled?: boolean;
  liveValidate?: boolean;
  presentation?: "portal" | "admin";
  tagName?: "form" | "div";
  widgetsOverride?: RegistryWidgetsType;
  templatesOverride?: Partial<TemplatesType>;
  formContext?: Record<string, unknown>;
};

const draft2020Validator = customizeValidator({ AjvClass: Ajv2020 });

function schemaValidator(schema: RJSFSchema) {
  return schema.$schema === "https://json-schema.org/draft/2020-12/schema" ? draft2020Validator : validator;
}

export function schemaFormDefaults(schema: RJSFSchema, formData = schema.default): Record<string, unknown> {
  return (getDefaultFormState(schemaValidator(schema), schema, formData, schema) ?? {}) as Record<string, unknown>;
}

export function schemaFormErrors(schema: RJSFSchema, formData: Record<string, unknown>, uiSchema: UiSchema = {}) {
  return schemaValidator(schema).validateFormData(formData, schema, undefined, errors => readableSchemaErrors(errors, schema), uiSchema).errors;
}

function readableSchemaErrors(errors: RJSFValidationError[], schema: RJSFSchema): RJSFValidationError[] {
  return errors.map(error => {
    if (error.name !== "required") {
      const messages: Record<string, string> = {
        type: error.params?.type === "string" ? "Enter text or remove this empty entry." : "Check the value in this field.",
        enum: "Choose one of the available options.",
        minLength: `Enter at least ${error.params?.limit} characters.`,
      };
      const message = messages[error.name || ""];
      return message ? { ...error, message, stack: message } : error;
    }
    const key = error.params?.missingProperty;
    const field = key && schema.properties?.[key];
    const label = field && typeof field === "object" ? field.title || key : key;
    const message = label ? `Please fill in “${label}”.` : "Please fill in the required field.";
    return { ...error, message, stack: message };
  });
}

export default function SchemaForm({ schema, formData, onChange, onSubmit, formKey, children, uiSchema, disabled, liveValidate = true, presentation = "portal", tagName, widgetsOverride, templatesOverride, formContext }: SchemaFormProps) {
  const idPrefix = useId();
  const Renderer = presentation === "admin" ? AntForm : Form;
  return (
    <Renderer
      key={formKey}
      tagName={tagName}
      idPrefix={idPrefix}
      schema={schema}
      validator={schemaValidator(schema)}
      transformErrors={errors => readableSchemaErrors(errors, schema)}
      formData={formData}
      formContext={formContext}
      disabled={disabled}
      liveValidate={liveValidate}
      showErrorList={false}
      widgets={widgetsOverride ?? (presentation === "portal" ? widgets : undefined)}
      templates={{ ...(presentation === "portal" ? templates : adminTemplates), ...templatesOverride }}
      uiSchema={{ ...uiSchema, "ui:options": { label: presentation === "admin", ...uiSchema?.["ui:options"] }, "ui:submitButtonOptions": { norender: true } }}
      onChange={(event) => onChange(event as IChangeEvent<Record<string, unknown>>)}
      onSubmit={(event) => onSubmit(event as IChangeEvent<Record<string, unknown>>)}
      className={presentation === "admin" ? "aist-schema-form" : "space-y-3"}
    >
      {children}
    </Renderer>
  );
}

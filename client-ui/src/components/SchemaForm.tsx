import AntForm, { Templates as antTemplates, Widgets as antWidgets } from "@rjsf/antd";
import type { IChangeEvent } from "@rjsf/core";
import { getDefaultFormState, TranslatableString } from "@rjsf/utils";
import type {
  IconButtonProps,
  RJSFSchema,
  RJSFValidationError,
  RegistryWidgetsType,
  UiSchema,
  WidgetProps,
} from "@rjsf/utils";
import validator, { customizeValidator } from "@rjsf/validator-ajv8";
import Ajv2020 from "ajv/dist/2020";
import { useId, type ComponentType } from "react";

/**
 * Shared provider-schema rendering, defaults and validation, in the library's Ant Design theme.
 */

/** Clearing a text field whose schema default is empty text leaves empty text, not a missing value. */
function clearsToEmptyDefault(Input: ComponentType<WidgetProps>) {
  return function ClearableInput(props: WidgetProps) {
    return <Input {...props} options={props.schema.default === "" ? { emptyValue: "", ...props.options } : props.options} />;
  };
}

const themeWidgets: RegistryWidgetsType = {
  TextareaWidget: clearsToEmptyDefault(antWidgets.TextareaWidget as ComponentType<WidgetProps>),
};

const themeTemplates = {
  BaseInputTemplate: clearsToEmptyDefault(antTemplates.BaseInputTemplate as ComponentType<WidgetProps>),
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
  uiSchema?: UiSchema;
  disabled?: boolean;
  liveValidate?: boolean;
  tagName?: "form" | "div";
  widgetsOverride?: RegistryWidgetsType;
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

export default function SchemaForm({ schema, formData, onChange, onSubmit, uiSchema, disabled, liveValidate = true, tagName, widgetsOverride, formContext }: SchemaFormProps) {
  const idPrefix = useId();
  return (
    <AntForm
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
      widgets={{ ...themeWidgets, ...widgetsOverride }}
      templates={themeTemplates}
      uiSchema={{ ...uiSchema, "ui:options": { label: true, ...uiSchema?.["ui:options"] }, "ui:submitButtonOptions": { norender: true } }}
      onChange={(event) => onChange(event as IChangeEvent<Record<string, unknown>>)}
      onSubmit={(event) => onSubmit(event as IChangeEvent<Record<string, unknown>>)}
      className="aist-schema-form"
    />
  );
}

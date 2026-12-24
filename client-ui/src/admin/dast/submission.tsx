import { Checkbox } from "antd";
import { useEffect, useState } from "react";
import { schemaFormErrors } from "../../components/SchemaForm";
import type { OnboardingAction } from "../../lib/dastOnboarding";
import type { SendAction } from "./delivery";

/** Validating, confirming and sending one action; input stays with its form until DAST accepts it. */
export function useSubmission(action: OnboardingAction, digest: string, disabled: boolean, send: SendAction) {
  const [confirmed, setConfirmed] = useState(false);
  const [showErrors, setShowErrors] = useState(false);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  // A confirmation covers only the document it was given for.
  useEffect(() => setConfirmed(false), [digest]);
  const ready = !disabled && !pending && (!action.confirmation || confirmed);
  /** Whether DAST accepted the values. */
  const submit = async (values: Record<string, unknown>, file?: File | File[]): Promise<boolean> => {
    if (!ready) return false;
    const errors = schemaFormErrors(action.form_schema, values, action.ui_schema);
    setShowErrors(errors.length > 0);
    setError(errors.map((item) => item.stack).join(" "));
    if (errors.length) return false;
    setPending(true);
    try {
      await send(action, values, file);
      setConfirmed(false);
      return true;
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "Could not confirm delivery. Your input is retained.");
      return false;
    } finally {
      setPending(false);
    }
  };
  /** The provider's form changed under the operator: what they entered needs another look. */
  const review = (message: string) => {
    setConfirmed(false);
    setShowErrors(true);
    setError(message);
  };
  const confirmation = action.confirmation && (
    <Checkbox checked={confirmed} disabled={disabled || pending} onChange={(event) => setConfirmed(event.target.checked)}>
      {action.confirmation}
    </Checkbox>
  );
  return { ready, pending, showErrors, error, setError, review, submit, confirmation };
}

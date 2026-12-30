import React from "react";
import { FieldList } from "./Fields.jsx";
import { SessionAttempts } from "./SessionAttempts.jsx";
import { term } from "./terms.jsx";
import { TokenFigures } from "./TokenBars.jsx";

/** How a declared field is drawn, by its kind; any other kind but sessions is shown as text. */
const DRAWN = {
  term: ({ run, field, value }) =>
    value && term(run, field.vocabulary, value).label,
  tokens: ({ value }) =>
    value?.total == null ? "" : <TokenFigures tokens={value} />,
};

const SESSIONS = "sessions";

/** A row's own fields that DAST declares for one place of its card, under its labels and in its order. */
export function RowFields({ run, row, place }) {
  const fields = run.descriptor.card_fields?.[place] ?? [];
  return (
    <>
      <FieldList
        items={fields
          .filter(({ kind }) => kind !== SESSIONS)
          .map((field) => ({
            key: field.name,
            label: field.label,
            value: DRAWN[field.kind]
              ? DRAWN[field.kind]({ run, field, value: row[field.name] })
              : row[field.name],
          }))}
      />
      {fields.some(({ kind }) => kind === SESSIONS) && (
        <SessionAttempts run={run} row={row} />
      )}
    </>
  );
}

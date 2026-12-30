import React from "react";
import { Descriptions } from "antd";

const present = (v) =>
  v !== null &&
  v !== undefined &&
  v !== "" &&
  (!Array.isArray(v) || v.length > 0);
const label = (k) =>
  k.replaceAll("_", " ").replace(/^./, (s) => s.toUpperCase());

function shown(value) {
  if (React.isValidElement(value)) return value;
  if (Array.isArray(value) && value.every((v) => typeof v !== "object"))
    return value.join(", ");
  if (typeof value === "object")
    return <pre>{JSON.stringify(value, null, 2)}</pre>;
  return String(value);
}

/** Labelled values, those that say something. */
export function FieldList({ items }) {
  const filled = items.filter(({ value }) => present(value));
  if (!filled.length) return null;
  return (
    <Descriptions
      size="small"
      column={1}
      bordered
      items={filled.map(({ key, label, value }) => ({
        key,
        label,
        children: shown(value),
      }))}
    />
  );
}

/** A record's filled values under their own names, as DAST sent them. */
export function Fields({ value }) {
  return (
    <FieldList
      items={Object.entries(value).map(([key, value]) => ({
        key,
        label: label(key),
        value,
      }))}
    />
  );
}

import React from "react";
import { Descriptions } from "antd";

const present = (v) =>
  v !== null &&
  v !== undefined &&
  v !== "" &&
  (!Array.isArray(v) || v.length > 0);
const label = (k) =>
  k.replaceAll("_", " ").replace(/^./, (s) => s.toUpperCase());

/** A record's filled values under their own names, as DAST sent them. */
export function Fields({ value }) {
  return (
    <Descriptions
      size="small"
      column={1}
      bordered
      items={Object.entries(value)
        .filter(([, v]) => present(v))
        .map(([key, v]) => ({
          key,
          label: label(key),
          children:
            typeof v === "object" ? (
              <pre>{JSON.stringify(v, null, 2)}</pre>
            ) : (
              String(v)
            ),
        }))}
    />
  );
}

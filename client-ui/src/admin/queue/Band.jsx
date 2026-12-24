import React from "react";
import { Alert } from "antd";

/** One line of the queue block's messages: a bold title, its detail and, with `onClose`, a way to dismiss it. */
export function Band({ type = "info", title, detail, onClose }) {
  return (
    <Alert
      showIcon
      type={type}
      closable={Boolean(onClose)}
      onClose={onClose}
      message={
        <>
          <strong>{title}</strong> {detail}
        </>
      }
    />
  );
}

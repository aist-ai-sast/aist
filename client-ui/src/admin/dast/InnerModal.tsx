import { Modal, type ModalProps } from "antd";
import { useEffect, useRef } from "react";

/** A modal inside the project's native dialog: Escape closes this one, not the dialog around it. */
export function InnerModal({ dismissable = true, onDismiss, ...props }: Omit<ModalProps, "onCancel" | "getContainer"> & {
  dismissable?: boolean;
  onDismiss: () => void;
}) {
  const host = useRef<HTMLDivElement>(null);
  const dismiss = useRef(onDismiss);
  dismiss.current = onDismiss;
  const { open } = props;
  useEffect(() => {
    if (!open) return;
    const dialog = host.current?.closest("dialog");
    const escape = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      event.preventDefault();
      event.stopPropagation();
      if (dismissable) dismiss.current();
    };
    dialog?.addEventListener("keydown", escape, true);
    return () => dialog?.removeEventListener("keydown", escape, true);
  }, [open, dismissable]);
  return (
    <div ref={host}>
      <Modal {...props} getContainer={false} closable={dismissable} maskClosable={dismissable} keyboard={dismissable}
        onCancel={() => dismissable && onDismiss()} />
    </div>
  );
}

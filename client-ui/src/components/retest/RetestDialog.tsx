import { CloudServerOutlined, GlobalOutlined, SyncOutlined, ToolOutlined } from "@ant-design/icons";
import { Alert, Button, ConfigProvider, Input, Modal, Space, Spin, Tag, Typography } from "antd";
import { useEffect, useRef, useState, type ComponentProps, type ReactNode } from "react";

import { fetchJson, toUserMessage } from "../../lib/api";
import { counted } from "../../lib/counted";
import { useRetestPreview, type RetestPreview } from "../../lib/retestPreview";
import SelectField from "../SelectField";
import { NO_EDITS, bySeverity, choicesOf, type RetestEdits } from "./retestPlan";
import RetestTable, { RetestAddresses, RetestFinding } from "./RetestTable";

type Props = {
  appearance: ComponentProps<typeof SelectField>["appearance"];
  findings: number[];
  previewUrl: string;
  startUrl: string;
  onClose: () => void;
  onStarted: (message: string) => void;
};

const CHOSEN_BY_DAST = "Chosen by DAST";

function Field({ icon, label, children }: { icon: ReactNode; label: string; children: ReactNode }) {
  return (
    <div>
      <Typography.Text strong><Space size={6}>{icon}{label}</Space></Typography.Text>
      <div style={{ marginTop: 6 }}>{children}</div>
    </div>
  );
}

/** Confirms which findings are re-tested and what is known about their fix, then queues the re-test. */
export default function RetestDialog({ appearance, findings, previewUrl, startUrl, onClose, onStarted }: Props) {
  const ask = useRetestPreview(previewUrl);
  const [preview, setPreview] = useState<RetestPreview | null>(null);
  const [edits, setEdits] = useState<RetestEdits>(NO_EDITS);
  const [error, setError] = useState("");
  const [pending, setPending] = useState(false);

  const firstAsk = useRef(ask);
  useEffect(() => {
    let shown = true;
    firstAsk.current(findings.map((finding) => ({ finding })), { tier: "", stand: "" }).then(
      (answer) => shown && setPreview({ ...answer, rows: bySeverity(answer.rows) }),
      (failure) => shown && setError(toUserMessage(failure)),
    );
    return () => { shown = false; };
  }, [findings]);

  const rows = preview?.rows ?? [];
  const refused = rows.filter((row) => row.refusal);
  const total = preview ? rows.length : findings.length;
  const only = rows.length === 1 && findings.length === 1 ? rows[0] : undefined;
  const { environment } = edits;

  /** What DAST objected to was the request as it stood. */
  const change = (edit: (now: RetestEdits) => RetestEdits) => {
    setPreview((now) => now && { ...now, refusal: "", rows: now.rows.map((row) => ({ ...row, refusal: "" })) });
    setEdits(edit);
  };
  const leaveOut = () =>
    setPreview((now) => now && { ...now, refusal: "", rows: now.rows.filter((row) => !row.refusal) });

  const start = async () => {
    if (!preview) return;
    const place = { tier: environment?.tier ?? "", stand: environment?.stand ?? "" };
    const choices = choicesOf(rows, edits);
    setPending(true);
    setError("");
    try {
      const answer = await ask(choices, place);
      if (answer.refusal || answer.rows.some((row) => row.refusal)) {
        setPreview({ ...answer, rows: bySeverity(answer.rows) });
        setPending(false);
        return;
      }
      await fetchJson(startUrl, { method: "POST", body: JSON.stringify({ findings: choices, ...place }) });
      onStarted(`Re-test of ${counted(total, "finding")} queued.`);
    } catch (failure) {
      setError(toUserMessage(failure));
      setPending(false);
    }
  };

  return (
    <Modal open centered width={findings.length === 1 ? 640 : 820} onCancel={onClose} maskClosable={!pending} closable={!pending} keyboard={!pending}
      title={<Space><SyncOutlined />{findings.length === 1 ? "Re-test finding" : `Re-test ${counted(total, "finding")}`}{preview ? <Tag>{preview.project}</Tag> : null}{preview?.version ? <Tag>{preview.version}</Tag> : null}</Space>}
      footer={
        <Space wrap>
          <Button disabled={pending} onClick={onClose}>Cancel</Button>
          <Button type="primary" icon={<SyncOutlined />} loading={pending}
            disabled={!rows.length || !!preview?.refusal || refused.length > 0} onClick={() => void start()}>
            Start re-test
          </Button>
        </Space>
      }>
      <ConfigProvider componentDisabled={pending}>
        <div style={{ display: "grid", gap: 16, minWidth: 0 }}>
          {error ? <Alert showIcon type="error" message={error} /> : null}
          {!preview && !error ? <Spin tip="Asking what can be re-tested"><div style={{ height: 120 }} /></Spin> : null}
          {preview ? (
            <>
              {preview.queueNotice ? <Alert showIcon type="warning" message={preview.queueNotice} /> : null}
              {preview.refusal ? <Alert showIcon type="error" message={preview.refusal} /> : null}
              {only ? <RetestFinding row={only} /> : (
                <RetestTable rows={rows} addressable={preview.environments !== null} edits={edits} onEdit={change} />
              )}
              {refused.length && refused.length < rows.length ? (
                <Alert showIcon type="error" message={`${counted(refused.length, "finding")} cannot be re-tested.`}
                  action={<Button size="small" onClick={leaveOut}>Leave out</Button>} />
              ) : null}
              {only && preview.environments ? (
                <Field icon={<GlobalOutlined />} label="Where to check">
                  <RetestAddresses row={only} value={edits.byFinding[only.finding]?.addresses}
                    onChange={(addresses) => change((now) => ({ ...now, byFinding: { [only.finding]: { addresses } } }))} />
                </Field>
              ) : null}
              <Field icon={<ToolOutlined />} label={only ? "Note" : "Note for all findings"}>
                <Input.TextArea aria-label={only ? "Note" : "Note for all findings"} autoSize={{ minRows: 2, maxRows: 5 }}
                  value={edits.note} onChange={(event) => setEdits((now) => ({ ...now, note: event.target.value }))}
                  placeholder={preview.environments
                    ? "Optional. What was fixed, or what to leave out, for example production."
                    : "Optional. What was fixed."} />
              </Field>
              {preview.environments?.length ? (
                <Field icon={<CloudServerOutlined />} label="Prepare environment">
                  <SelectField appearance={appearance} hideLabel label="Prepare environment"
                    value={environment?.label ?? CHOSEN_BY_DAST}
                    onChange={(label) => change((now) => ({
                      ...now, environment: preview.environments?.find((item) => item.label === label),
                    }))}
                    options={[CHOSEN_BY_DAST, ...preview.environments.map(({ label }) => label)].map(
                      (label) => ({ value: label, label }))} />
                </Field>
              ) : null}
            </>
          ) : null}
        </div>
      </ConfigProvider>
    </Modal>
  );
}

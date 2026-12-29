import { CloudServerOutlined, FieldTimeOutlined, SyncOutlined, ToolOutlined } from "@ant-design/icons";
import { Alert, Button, ConfigProvider, Input, Modal, Space, Spin, Tag, Typography } from "antd";
import { useEffect, useRef, useState, type ComponentProps } from "react";

import { fetchJson, toUserMessage } from "../../lib/api";
import { counted } from "../../lib/counted";
import { useRetestPreview, type RetestPreview } from "../../lib/retestPreview";
import SelectField from "../SelectField";
import { NO_EDITS, choicesOf, firstEnvironment, planOf, type RetestEdits, type RetestLine } from "./retestPlan";
import RetestTable from "./RetestTable";

type Props = {
  appearance: ComponentProps<typeof SelectField>["appearance"];
  findings: number[];
  previewUrl: string;
  startUrl: string;
  onClose: () => void;
  onStarted: (message: string) => void;
};

const findingsIn = (lines: RetestLine[]) => new Set(lines.map(({ row }) => row.finding)).size;

/** Confirms which findings are re-tested and on which address, then queues the re-test. */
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
      (answer) => {
        if (!shown) return;
        // Nothing is chosen yet, so an objection to the request as a whole is not one to show.
        setPreview({ ...answer, refusal: "" });
        setEdits({ ...NO_EDITS, environment: firstEnvironment(answer) });
      },
      (failure) => shown && setError(toUserMessage(failure)),
    );
    return () => { shown = false; };
  }, [findings]);

  const groups = preview ? planOf(preview, edits) : [];
  const lines = groups.flatMap((group) => group.lines);
  const isBlocked = (line: RetestLine) => Boolean(preview?.environments && !line.address) || Boolean(line.refusal);
  const blocked = lines.filter(isBlocked);
  const total = preview ? findingsIn(lines) : findings.length;
  const severalAddresses = lines.length - total;
  const { environment } = edits;

  /** An objection to the request as a whole was about the request as it stood. */
  const change = (edit: (now: RetestEdits) => RetestEdits) => {
    setPreview((now) => now && { ...now, refusal: "" });
    setEdits(edit);
  };
  const chooseEnvironment = (label: string) => {
    change((now) => ({
      ...now,
      environment: preview?.environments?.find((item) => item.label === label),
      byService: {},
      byFinding: Object.fromEntries(
        Object.entries(now.byFinding).filter(([, own]) => own.note).map(([key, own]) => [key, { note: own.note }]),
      ),
    }));
  };
  const leaveOut = () => {
    const kept = new Set(lines.filter((line) => !isBlocked(line)).map(({ row }) => row));
    setPreview((now) => now && { ...now, refusal: "", rows: now.rows.filter((row) => kept.has(row)) });
  };

  const start = async () => {
    if (!preview) return;
    const place = { tier: environment?.tier ?? "", stand: environment?.stand ?? "" };
    const choices = choicesOf(preview, lines, edits.note);
    setPending(true);
    setError("");
    try {
      const answer = await ask(choices, place);
      if (answer.refusal || answer.rows.some((row) => row.refusal)) {
        // The addresses the requester chose stay; only what DAST objects to is new.
        const refusals = new Map(answer.rows.map((row) => [`${row.finding}@${row.found_at}`, row]));
        setPreview({
          ...preview, refusal: answer.refusal,
          rows: preview.rows.map((row) => {
            const said = refusals.get(`${row.finding}@${row.found_at}`);
            return said?.refusal ? { ...row, address: said.address, refusal: said.refusal } : row;
          }),
        });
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
    <Modal open centered width={920} onCancel={onClose} maskClosable={!pending} closable={!pending} keyboard={!pending}
      title={<Space><SyncOutlined />{`Re-test ${counted(total, "finding")}`}{preview ? <Tag>{preview.project}</Tag> : null}{preview?.version ? <Tag>{preview.version}</Tag> : null}</Space>}
      footer={
        <Space wrap>
          <Button disabled={pending} onClick={onClose}>Cancel</Button>
          <Button type="primary" icon={<SyncOutlined />} loading={pending}
            disabled={!lines.length || !!preview?.refusal || blocked.length > 0} onClick={() => void start()}>
            Start re-test
          </Button>
        </Space>
      }>
      <ConfigProvider componentDisabled={pending}>
        <div style={{ display: "grid", gap: 16, minWidth: 0 }}>
          {error ? <Alert showIcon type="error" message={error} /> : null}
          {!preview && !error ? <Spin tip="Finding out where each finding can be checked"><div style={{ height: 120 }} /></Spin> : null}
          {preview ? (
            <>
              {preview.queueNotice ? <Alert showIcon type="warning" message={preview.queueNotice} /> : null}
              {preview.environments?.length ? (
                <div>
                  <Typography.Text strong><Space size={6}><CloudServerOutlined />Check on</Space></Typography.Text>
                  <div style={{ marginTop: 6 }}>
                    <SelectField appearance={appearance} hideLabel label="Check on" value={environment?.label ?? ""}
                      onChange={chooseEnvironment}
                      options={preview.environments.map(({ label }) => ({ value: label, label }))} />
                  </div>
                </div>
              ) : null}
              {preview.refusal ? <Alert showIcon type="error" message={preview.refusal} /> : null}
              {environment?.production ? <Alert showIcon type="warning" message="These checks run on production." /> : null}
              <RetestTable groups={groups} addressable={preview.environments !== null} onEdit={change} />
              {severalAddresses ? (
                <Typography.Text type="secondary">
                  Some findings were found at several addresses and will be checked at each.
                </Typography.Text>
              ) : null}
              {blocked.length ? (
                <Alert showIcon type="error"
                  message={`${counted(findingsIn(blocked), "finding")} cannot be checked as chosen. Change the address or leave ${findingsIn(blocked) === 1 ? "it" : "them"} out.`}
                  action={blocked.length < lines.length ? <Button size="small" onClick={leaveOut}>Leave out</Button> : null} />
              ) : null}
              <div>
                <Typography.Text strong><Space size={6}><ToolOutlined />What was fixed</Space></Typography.Text>
                <Input.TextArea aria-label="What was fixed" style={{ marginTop: 6 }} autoSize={{ minRows: 2, maxRows: 5 }}
                  value={edits.note} onChange={(event) => setEdits((now) => ({ ...now, note: event.target.value }))}
                  placeholder="Optional. Helps the check look in the right place." />
              </div>
              <Typography.Text type="secondary">
                <FieldTimeOutlined /> One pipeline checks all of them. Each finding gets its answer as a comment.
              </Typography.Text>
            </>
          ) : null}
        </div>
      </ConfigProvider>
    </Modal>
  );
}

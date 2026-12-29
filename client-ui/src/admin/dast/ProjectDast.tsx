import { CloseOutlined, LinkOutlined, PlusOutlined } from "@ant-design/icons";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Alert, Button, Select, Spin, Typography } from "antd";
import { useCallback, useEffect, useRef, useState } from "react";
import { fetchJson, toUserMessage } from "../../lib/api";
import { DELETE_ACTION, type OnboardingSummary, type OnboardingTask } from "../../lib/dastOnboarding";
import { newRequestId } from "../../lib/requestId";
import { useDelivery } from "./delivery";
import { ProjectBindings } from "./ProjectBindings";
import { REFRESH_INTERVAL_MS } from "./taskDocument";
import { TaskPanel } from "./TaskPanel";
import { TaskRemoval } from "./TaskRemoval";

export type Project = { projectId: number; organizationId: number; name: string };
type Integration = { id: number; name: string; integration_type: string; is_active: boolean };

const TASK_PLACEHOLDER = "00000000-0000-0000-0000-000000000001";
const REQUEST_PLACEHOLDER = "00000000-0000-0000-0000-000000000002";

export function ProjectDast({ project, routes, active, close }: {
  project: Project;
  routes: DOMStringMap;
  active: boolean;
  close: () => void;
}) {
  const client = useQueryClient();
  const [refusal, setRefusal] = useState("");
  const [instance, setInstance] = useState<number>();
  const [selected, setSelected] = useState("");
  const [opened, setOpened] = useState<string[]>([]);
  const [showBindings, setShowBindings] = useState(false);
  const createId = useRef<string>();
  const listUrl = routes.projectUrl!.replace("/0/", `/${project.projectId}/`);
  const listKey = ["dast-onboarding", project.projectId];

  const taskUrl = useCallback((id: string) => routes.taskUrl!.replace(TASK_PLACEHOLDER, id), [routes]);
  const receiptUrl = useCallback((id: string, request: string) =>
    routes.receiptUrl!.replace(TASK_PLACEHOLDER, id).replace(REQUEST_PLACEHOLDER, request), [routes]);
  const { operations, send, settle, retry } = useDelivery({
    taskUrl,
    receiptUrl,
    active,
    onSettled: useCallback((failure: string) => {
      setRefusal(failure);
      void client.invalidateQueries({ queryKey: ["dast-onboarding"] });
    }, [client]),
  });

  const integrations = useQuery({
    queryKey: ["dast-integrations", project.organizationId],
    queryFn: async () => {
      const payload = await fetchJson<Integration[] | { results: Integration[] }>(
        routes.integrationsUrl!.replace("/0/", `/${project.organizationId}/`));
      return (Array.isArray(payload) ? payload : payload.results)
        .filter((item) => item.integration_type === "DAST" && item.is_active);
    },
    enabled: active && Boolean(project.organizationId),
  });
  const list = useQuery({
    queryKey: listKey,
    queryFn: () => fetchJson<OnboardingSummary[]>(listUrl),
    enabled: active,
    refetchInterval: REFRESH_INTERVAL_MS,
  });
  const tasks = list.data ?? [];
  const online = list.isSuccess;
  const current = tasks.some((task) => task.id === selected) ? selected : tasks[0]?.id ?? "";
  if (current !== selected) setSelected(current);
  if (current && !opened.includes(current)) setOpened([...opened, current]);

  // A task that left the list settles what was sent to it: its deletion succeeded, nothing else can arrive.
  const listed = useRef(new Set<string>());
  useEffect(() => {
    if (!list.data) return;
    const present = new Set(list.data.map((task) => task.id));
    for (const { taskId, decision } of operations)
      if (listed.current.has(taskId) && !present.has(taskId))
        settle(decision.request_id, decision.action === DELETE_ACTION ? "" : "Conversation deleted; delivery is no longer available.");
    listed.current = present;
  }, [list.data, operations, settle]);

  const choice = instance ?? integrations.data?.[0]?.id;
  const deletingTask = (task: OnboardingSummary) => task.deleting
    || operations.some((item) => item.taskId === task.id && item.decision.action === DELETE_ACTION);

  const select = (id: string) => {
    setSelected(id);
    setShowBindings(false);
  };
  const create = useMutation({
    mutationFn: () => {
      // The same id until AIST confirms it, so a repeated click cannot create a second task.
      createId.current ??= newRequestId();
      return fetchJson<OnboardingTask>(listUrl, {
        method: "POST", body: JSON.stringify({ id: createId.current, integration_id: choice }),
      });
    },
    onSuccess: async ({ document: _document, ...task }) => {
      createId.current = undefined;
      await client.cancelQueries({ queryKey: listKey });
      client.setQueryData<OnboardingSummary[]>(listKey, (known = []) =>
        [{ ...task, title: null, status: null, document_version: "" }, ...known.filter((item) => item.id !== task.id)]);
      select(task.id);
      void client.invalidateQueries({ queryKey: listKey });
    },
  });
  const problems = [
    !project.organizationId && "Assign this project to an organization before configuring DAST.",
    integrations.isSuccess && !integrations.data.length && "Configure an active DAST integration for this organization first.",
    integrations.isError && toUserMessage(integrations.error),
    // Not `isError`, which a list that never loaded leaves for the duration of each new attempt.
    list.errorUpdatedAt > list.dataUpdatedAt && "Could not refresh the conversation. Your input is retained.",
    create.isError && toUserMessage(create.error),
  ].filter((problem) => typeof problem === "string");

  return (
    <>
      <header className="dast-project-heading">
        <h3>{project.name}</h3>
        <Button type="text" aria-label="Close" icon={<CloseOutlined />} onClick={close} />
      </header>
      <div className="dast-project-body">
      {problems.map((problem) => <Alert key={problem} banner type="warning" message={problem} role="alert" />)}
      {refusal && <Alert banner closable type="warning" message={refusal} role="alert" onClose={() => setRefusal("")} />}
      <div data-dast="delivery" role="status">
        {operations.filter((item) => item.state !== "awaiting").map((item) => (
          <Alert key={item.decision.request_id} banner type="info"
            message={item.state === "sending" ? "Sending request…" : "Delivery was not confirmed. Your original request is retained."}
            action={item.state === "unconfirmed" && <Button size="small" onClick={() => void retry(item)}>Retry delivery</Button>} />
        ))}
      </div>
      <div className="dast-workspace">
        <aside className="dast-sessions">
          <label htmlFor="dast-instance">DAST instance</label>
          <Select id="dast-instance" value={choice} onChange={setInstance}
            options={integrations.data?.map((item) => ({ value: item.id, label: item.name }))} />
          <Button type="primary" icon={<PlusOutlined />} loading={create.isPending} disabled={!choice} onClick={() => create.mutate()}>
            Add a new target
          </Button>
          <nav aria-label="Onboarding conversations">
            {tasks.map((task) => {
              const title = task.title || "New target";
              const deleting = deletingTask(task);
              const open = task.id === current && !showBindings;
              return (
                <div key={task.id} className={`dast-session${open ? " active" : ""}`}>
                  <button type="button" className="dast-session-select" aria-current={open} onClick={() => select(task.id)}>
                    <strong>{title}</strong>
                    <small>{deleting ? "Deleting…" : task.status || task.provider_state || (task.title ? "Not started" : "Loading form…")}</small>
                  </button>
                  <TaskRemoval task={task} title={title} url={taskUrl(task.id)} disabled={!online || deleting} send={send} />
                </div>
              );
            })}
          </nav>
          <Button icon={<LinkOutlined />} onClick={() => setShowBindings(true)}>Project bindings</Button>
        </aside>
        <main className="dast-main">
          {list.isPending && !showBindings && <Spin className="dast-empty" />}
          {list.isSuccess && !tasks.length && !showBindings && (
            <Typography.Paragraph type="secondary" className="dast-empty">Open a conversation or add a new target.</Typography.Paragraph>
          )}
          {tasks.filter((task) => opened.includes(task.id)).map((task) => (
            <TaskPanel key={task.id} task={task} url={taskUrl(task.id)} now={list.dataUpdatedAt} listed={online} send={send}
              active={active && !showBindings && task.id === current} deleting={deletingTask(task)}
              busy={operations.some((item) => item.taskId === task.id)} />
          ))}
          {project.organizationId > 0 && (
            <ProjectBindings routes={routes} project={project} shown={active && showBindings}
              revision={JSON.stringify(tasks.map((task) => task.binding_results))} />
          )}
        </main>
      </div>
      </div>
    </>
  );
}

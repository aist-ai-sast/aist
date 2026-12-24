import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createRoot } from "react-dom/client";
import { AdminTheme } from "../shared/AdminTheme";
import { ProjectDast, type Project } from "./ProjectDast";
import "./style.css";

/** Shows the DAST tab of the project dialog; the page owns the dialog and announces the opened project. */
function mountProjectDast(section: HTMLElement, modal: HTMLDialogElement): void {
  const root = createRoot(section);
  let project: Project | undefined;
  let client = new QueryClient();
  const render = () => root.render(project && (
    <QueryClientProvider client={client}>
      <AdminTheme>
        <ProjectDast key={project.projectId} project={project} routes={section.dataset}
          active={modal.open && !section.hidden} close={() => modal.close()} />
      </AdminTheme>
    </QueryClientProvider>
  ));
  const tab = (dast: boolean) => {
    section.hidden = !dast;
    const general = modal.querySelector<HTMLElement>("#aist-project-edit-form");
    if (general) general.hidden = dast;
    modal.classList.toggle("dast-editor-open", dast);
    modal.querySelectorAll<HTMLButtonElement>("[data-project-tab]").forEach((button) => {
      const active = (button.dataset.projectTab === "dast") === dast;
      button.classList.toggle("active", active);
      button.setAttribute("aria-pressed", String(active));
    });
    render();
  };
  modal.addEventListener("aist:project-open", (event) => {
    const next = (event as CustomEvent<Project>).detail;
    if (project?.projectId !== next.projectId) {
      project = next;
      // "always": a lost connection is reported as a failed refresh instead of pausing silently.
      client = new QueryClient({ defaultOptions: { queries: { retry: false, networkMode: "always" } } });
    }
    tab(false);
  });
  modal.addEventListener("close", render);
  modal.querySelectorAll<HTMLButtonElement>("[data-project-tab]").forEach((button) => {
    button.onclick = () => tab(button.dataset.projectTab === "dast");
  });
}

const section = document.getElementById("aist-project-dast");
const modal = document.getElementById("aistProjectModal");
if (section && modal instanceof HTMLDialogElement) mountProjectDast(section, modal);

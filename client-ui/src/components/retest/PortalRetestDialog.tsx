import { useQueryClient } from "@tanstack/react-query";
import { ConfigProvider } from "antd";
import type { ComponentProps } from "react";
import { useNavigate } from "react-router-dom";

import { portalTheme } from "../../lib/portalTheme";
import { getRoute } from "../../lib/routes";
import { useToast } from "../ToastProvider";
import RetestDialog from "./RetestDialog";

/** The re-test window in the portal's theme; a queued re-test leads to the pipelines page. */
export default function PortalRetestDialog({ findings, onClose }: Pick<ComponentProps<typeof RetestDialog>, "findings" | "onClose">) {
  const navigate = useNavigate();
  const toast = useToast();
  const queryClient = useQueryClient();
  const started = (message: string) => {
    void queryClient.invalidateQueries({ queryKey: ["findings-page"] });
    void queryClient.invalidateQueries({ queryKey: ["finding"] });
    toast.push(message, "success");
    navigate(getRoute("ui_pipelines_path"));
  };
  return (
    <ConfigProvider theme={portalTheme}>
      <RetestDialog appearance="portal" findings={findings} onClose={onClose} onStarted={started}
        previewUrl={getRoute("findings_retest_preview_url")} startUrl={getRoute("findings_retest_url")} />
    </ConfigProvider>
  );
}

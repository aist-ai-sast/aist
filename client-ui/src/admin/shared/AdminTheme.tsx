import { ConfigProvider, type ThemeConfig } from "antd";
import { useMemo, type ReactNode } from "react";

export function adminColor(name: string): string {
  return getComputedStyle(document.documentElement)
    .getPropertyValue(`--color-${name}`)
    .trim();
}

/** Ant Design theme built from the host admin's brand tokens. */
export function AdminTheme({
  children,
  container,
}: {
  children: ReactNode;
  container?: HTMLElement;
}) {
  const theme = useMemo<ThemeConfig>(
    () => ({
      token: {
        colorPrimary: adminColor("dd-interactive-700") || undefined,
        colorInfo: adminColor("dd-interactive-700") || undefined,
        colorInfoBg: adminColor("dd-interactive-50") || undefined,
        colorInfoBorder: adminColor("dd-interactive-200") || undefined,
        colorLink: adminColor("dd-interactive-700") || undefined,
        colorText: adminColor("text") || undefined,
        colorTextSecondary: adminColor("text-muted") || undefined,
        colorBgLayout: adminColor("ground") || undefined,
        colorBgContainer: adminColor("surface") || undefined,
        colorBorder: adminColor("border") || undefined,
        colorBorderSecondary: adminColor("border") || undefined,
        colorSuccess: adminColor("panel-green") || undefined,
        colorWarning: adminColor("panel-yellow") || undefined,
        colorWarningBg: adminColor("severity-medium-bg") || undefined,
        colorWarningBorder: adminColor("severity-medium-bg") || undefined,
        colorErrorBg: adminColor("severity-critical-bg") || undefined,
        colorError: adminColor("panel-red") || undefined,
        borderRadius: 8,
        fontFamily: "var(--font-sans, sans-serif)",
        fontSize: 14,
        controlHeight: 36,
      },
      components: {
        Button: {
          primaryColor: adminColor("dd-on-primary") || undefined,
          colorPrimary: adminColor("dd-primary-700") || undefined,
          colorPrimaryHover: adminColor("dd-primary-800") || undefined,
          colorPrimaryActive: adminColor("dd-primary-900") || undefined,
        },
        Menu: { itemSelectedBg: adminColor("dd-interactive-50") || undefined },
        Steps: { controlItemBgActive: adminColor("dd-interactive-50") || undefined },
        Table: { headerBg: adminColor("ground") || undefined },
        Tabs: { horizontalMargin: "0 0 14px 0" },
      },
    }),
    [],
  );
  return (
    <ConfigProvider
      theme={theme}
      getPopupContainer={(trigger) =>
        container ?? trigger?.closest<HTMLElement>("dialog") ?? document.body
      }
    >
      {children}
    </ConfigProvider>
  );
}

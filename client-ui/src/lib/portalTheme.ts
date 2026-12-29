import { theme, type ThemeConfig } from "antd";
import { emerald, slate } from "tailwindcss/colors";
import { boxShadow, colors, fontFamily } from "../portalTheme.json";

const { night, brand, amber, danger } = colors;
const statusColors = {
  colorSuccess: emerald[300],
  colorInfo: brand[500],
  colorWarning: amber[400],
  colorError: danger[500],
};

/** Use the portal's Tailwind palette for Ant Design surfaces, including overlays mounted on body. */
export const portalTheme: ThemeConfig = {
  algorithm: theme.darkAlgorithm,
  token: {
    ...statusColors,
    fontFamily: fontFamily.sans.join(", "),
    // Above the mobile navigation (70), below the portal's Radix select menu (100).
    zIndexPopupBase: 80,
    borderRadius: 12,
    borderRadiusLG: 16,
    controlHeight: 40,
    colorBgBase: night[900],
    colorBgLayout: night[800],
    colorBgContainer: night[600],
    colorBgElevated: night[700],
    colorBgMask: night[900] + "b3",
    colorBorder: night[500],
    colorBorderSecondary: night[500],
    colorText: slate[100],
    colorTextSecondary: slate[300],
    colorTextTertiary: slate[400],
    colorTextPlaceholder: slate[400],
    colorPrimary: brand[500],
    colorPrimaryHover: brand[600],
    colorLink: brand[500],
    colorInfoBg: brand[500] + "1a",
    colorInfoBorder: brand[500] + "66",
    colorSuccessBg: emerald[400] + "1a",
    colorSuccessBorder: emerald[400] + "66",
    colorErrorBg: danger[500] + "1a",
    colorErrorBorder: danger[500] + "66",
  },
  components: {
    Button: {
      colorPrimary: brand[500],
      primaryColor: night[900],
      primaryShadow: "none",
      defaultShadow: "none",
      defaultHoverBg: night[600],
      fontWeight: 500,
    },
    Modal: { boxShadow: `0 0 0 1px ${night[500]}, ${boxShadow.panel}` },
    Select: {
      optionSelectedBg: night[600],
      optionActiveBg: night[700],
      optionSelectedColor: "#ffffff",
    },
    Table: {
      colorBgContainer: night[700],
      headerBg: night[600],
      headerColor: slate[300],
      headerSortActiveBg: night[500],
      headerSortHoverBg: night[500],
      bodySortBg: night[700],
      rowHoverBg: night[600],
    },
    Tag: {
      ...statusColors,
      defaultBg: night[800],
      defaultColor: slate[300],
      borderRadiusSM: 999,
      lineHeightSM: 2,
    },
  },
};

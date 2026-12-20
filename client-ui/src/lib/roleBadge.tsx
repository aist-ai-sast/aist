import { CrownOutlined, EditOutlined, EyeOutlined, SafetyCertificateOutlined } from "@ant-design/icons";

const owner = { icon: CrownOutlined, color: "border-brand-500/60 bg-brand-500/15 text-brand-100" };
const reader = { icon: EyeOutlined, color: "border-night-400/70 bg-night-700/70 text-slate-200" };
const styles = new Map([
  ["Owner", owner],
  ["Superuser", owner],
  ["Maintainer", { icon: SafetyCertificateOutlined, color: "border-emerald-500/40 bg-emerald-500/10 text-emerald-100" }],
  ["Writer", { icon: EditOutlined, color: "border-sky-500/40 bg-sky-500/10 text-sky-100" }],
]);

export function getRoleBadgeClass(roleName: string): string {
  return (styles.get(roleName) ?? reader).color;
}

export function getRoleIcon(roleName: string) {
  const Icon = (styles.get(roleName) ?? reader).icon;
  return <Icon aria-hidden />;
}

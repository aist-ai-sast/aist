import type { MembershipOptions, ProjectOption } from "./orgMembers";

export function membershipOptions(projects: ProjectOption[], roleIds = [5, 2, 3, 4]): MembershipOptions {
  return {
    roles: [{ id: 5, name: "Reader" }, { id: 2, name: "Writer" }, { id: 3, name: "Maintainer" }, { id: 4, name: "Owner" }],
    default_role_id: 5, role_ids: roleIds, projects,
  };
}

export function projectOption(id: number, name: string, overrides: Partial<ProjectOption> = {}): ProjectOption {
  return { id, name, role_id: null, role_ids: [5, 2, 3, 4], allowed_actions: ["project_operate"], ...overrides };
}

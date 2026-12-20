import { describe, expect, it } from "vitest";
import { assignmentOptions } from "../lib/orgMembers";

describe("Shared role selector", () => {
  const roles = [{ id: 20, name: "Reviewer" }, { id: 8, name: "Developer" }];

  it("only offers bulk choices the server returned for every selected project", () => {
    const options = assignmentOptions(roles, [{ role_ids: [8] }, { role_ids: [8, 20] }]);
    expect(options).toEqual([
      { value: "20", label: "Reviewer", disabled: true },
      { value: "8", label: "Developer", disabled: false },
    ]);
  });
});

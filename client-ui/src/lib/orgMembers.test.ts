// @vitest-environment jsdom
import { describe, expect, it } from "vitest";

import { inviteResultMessage, type InviteResult } from "./orgMembers";

const BASE: InviteResult = {
  invitation_id: 1,
  email: "new.user@example.com",
  outcome: "invited",
};

describe("inviteResultMessage", () => {
  it("distinguishes creation from delivery", () => {
    expect(inviteResultMessage(BASE)).toContain("Check delivery");
  });

  it("does not claim an email was sent when an existing user was silently added", () => {
    const result: InviteResult = { email: BASE.email, user_id: 1, outcome: "added" };
    const message = inviteResultMessage(result);
    expect(message).not.toBe("Invitation sent.");
    expect(message).toContain(result.email);
    expect(message.toLowerCase()).toContain("no email was sent");
  });
});

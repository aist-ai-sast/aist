// @vitest-environment jsdom
import { describe, expect, it } from "vitest";

import { inviteResultMessage, type InviteResult } from "./orgMembers";

const BASE: InviteResult = {
  invitation_id: 1,
  email: "new.user@example.com",
};

describe("inviteResultMessage", () => {
  it("names the invitee and points to delivery rather than claiming the email arrived", () => {
    const message = inviteResultMessage(BASE);
    expect(message).toContain(BASE.email);
    expect(message).toContain("Check delivery");
    expect(message).not.toBe("Invitation sent.");
  });
});

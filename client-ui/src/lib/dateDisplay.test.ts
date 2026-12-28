import { describe, expect, it } from "vitest";
import { formatDurationFromSeconds } from "./dateDisplay";

describe("formatDurationFromSeconds", () => {
  it("formats human readable duration", () => {
    expect(formatDurationFromSeconds(0)).toBe("0 sec");
    expect(formatDurationFromSeconds(59)).toBe("59 sec");
    expect(formatDurationFromSeconds(1800)).toBe("30 min");
    expect(formatDurationFromSeconds(7200)).toBe("2 h");
    expect(formatDurationFromSeconds(8100)).toBe("2 h 15 min");
  });
});

import { describe, expect, it } from "vitest";

import {
  formatCompactTokens,
  formatCount,
  formatDuration,
} from "./dastRun";
describe("optional values never render as a zero", () => {
  it("returns null instead of substituting a number the report did not carry", () => {
    expect(formatCount(null)).toBeNull();
    expect(formatCount(undefined)).toBeNull();
    expect(formatCompactTokens(null)).toBeNull();
    expect(formatDuration(null)).toBeNull();
  });

  it("keeps a genuine zero, which is a reported fact rather than an absence", () => {
    expect(formatCount(0)).toBe("0");
    expect(formatCompactTokens(0)).toBe("0");
    expect(formatDuration(0)).toBe("0s");
  });
});

describe("token formatting", () => {
  it("compacts the headline and keeps the detail exact", () => {
    expect(formatCompactTokens(93_556_484)).toBe("93.6M");
    expect(formatCompactTokens(951_808)).toBe("952k");
    expect(formatCompactTokens(1_117)).toBe("1k");
    expect(formatCompactTokens(999)).toBe("999");
    expect(formatCount(90_024_238)).toBe("90,024,238");
  });
});

describe("duration", () => {
  it("formats hours, minutes and seconds", () => {
    expect(formatDuration(3_605)).toBe("1h 0m 5s");
  });

  it("drops empty leading units", () => {
    expect(formatDuration(49)).toBe("49s");
    expect(formatDuration(125)).toBe("2m 5s");
  });
});

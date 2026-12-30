import { describe, expect, it } from "vitest";

import {
  dastOutcomeNarrative,
  inferMarkdownStructure,
  type DastOutcomeCode,
} from "./dastNarrative";

const MITIGATION =
  "Set DEBUG=False on every internet-facing deployment (shop and admin) of the test stands. Return a clean 404 when a language file is missing. Set ALLOWED_HOSTS to the explicit host list rather than ['*']. Generic hardening: ensure DEBUG defaults to False and require an explicit opt-in only for local dev; keep a generic 500 handler; restrict the schema page on deployed stands.";

const IMPACT =
  "- An unauthenticated attacker reads the complete list of internal routes.\n- An error page discloses the database host db.internal.example.test.\n- The value is limited to reconnaissance.";

describe("inferMarkdownStructure", () => {
  it("leaves an already-bulleted block untouched", () => {
    const result = inferMarkdownStructure(IMPACT);
    expect(result.split("\n")).toHaveLength(3);
    expect(result).toMatch(/^- An unauthenticated attacker reads/);
  });

  it("splits a bulletless multi-sentence paragraph into one bullet per sentence", () => {
    const result = inferMarkdownStructure(MITIGATION);
    const lines = result.split("\n");
    expect(lines[0]).toBe("- Set DEBUG=False on every internet-facing deployment (shop and admin) of the test stands.");
    expect(lines).toContain("- Set ALLOWED_HOSTS to the explicit host list rather than ['*'].");
  });

  it("nests a 'Label: item; item; item' sentence into a labeled sub-list", () => {
    const result = inferMarkdownStructure(MITIGATION);
    expect(result).toContain("- Generic hardening:");
    expect(result).toContain("  - ensure DEBUG defaults to False and require an explicit opt-in only for local dev");
    expect(result).toContain("  - keep a generic 500 handler");
    expect(result).toContain("  - restrict the schema page on deployed stands");
  });

  it("does not force a short 1-2 sentence paragraph into a list", () => {
    const result = inferMarkdownStructure("Rotate the credential immediately. Notify the security team.");
    expect(result).toBe("Rotate the credential immediately. Notify the security team.");
  });

  it("does not split sentence boundaries inside version strings or domains", () => {
    const result = inferMarkdownStructure(
      "Confirmed on build 1.2.3.45678. Same impact as before. See shop.example/api for the affected route.",
    );
    // Would incorrectly fragment on "1.2.3.45678" or "shop.example/api" if the
    // sentence boundary regex fired on every period instead of only real ones.
    expect(result.split("\n")).toHaveLength(3);
    expect(result).toContain("- Confirmed on build 1.2.3.45678.");
    expect(result).toContain("- See shop.example/api for the affected route.");
  });

  it.each([
    ["code", "if err != nil {\n    return err\n}\nuse(x)"],
    ["a table", "| a | b |\n|---|---|\n| 1 | 2 |"],
    ["a numbered list", "1) First. Second. Third.\n2) Next."],
    ["a nested list", "- A\n  - B"],
    ["separate paragraphs", "One. Two. Three.\n\nFour."],
    ["a one-line heading", "# One. Two. Three. Four."],
  ])("returns %s as authored", (_name, text) => {
    expect(inferMarkdownStructure(text)).toBe(text);
  });

  it("returns an empty string for empty input", () => {
    expect(inferMarkdownStructure(undefined)).toBe("");
    expect(inferMarkdownStructure("")).toBe("");
  });
});

describe("dastOutcomeNarrative", () => {
  it.each([
    ["SUCCESS_WITH_FINDINGS", "DAST scan completed", "success"],
    ["SUCCESS_CLEAN", "DAST scan completed cleanly", "success"],
    ["POLICY_NO_ELIGIBLE_STAND", "No eligible stand", "warning"],
    ["SOURCE_DRIFT", "Source changed during the scan", "warning"],
    ["PROVIDER_FAILED", "DAST provider failed", "warning"],
    ["PROVIDER_CREDENTIALS_EXPIRED", "DAST provider credentials expired", "warning"],
    ["RUNTIME_FAILED", "DAST scan could not start", "warning"],
    ["INVALID_RESULT", "DAST result rejected", "warning"],
    ["CANCELLED", "DAST scan cancelled", "neutral"],
    ["TIMEOUT", "DAST scan timed out", "warning"],
  ] as Array<[DastOutcomeCode, string, string]>)(
    "maps %s to a stable public narrative",
    (code, title, tone) => {
      expect(dastOutcomeNarrative(code)).toMatchObject({ title, tone });
    },
  );

  it("does not invent a narrative without a structured code", () => {
    expect(dastOutcomeNarrative(null)).toBeNull();
  });
});

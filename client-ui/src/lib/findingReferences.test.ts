import { describe, expect, it } from "vitest";

import { parseReferences } from "./findingReferences";

describe("parseReferences", () => {
  it.each([
    ["one per line", "CWE-639\nhttps://a.example\n", ["CWE-639", "https://a.example"]],
    ["a stored Python list", "['https://a.example', 'https://b.example']", ["https://a.example", "https://b.example"]],
    ["a list with an apostrophe", `["https://a.example/o'x", 'https://b.example']`, ["https://a.example/o'x", "https://b.example"]],
    ["a JSON list", '["https://a.example","https://b.example"]', ["https://a.example", "https://b.example"]],
    ["an empty list", "[]", []],
    ["a bracketed name", "[CWE-89]", ["[CWE-89]"]],
    ["footnotes", "[1] https://a.example\n[2] https://b.example [x]", ["[1] https://a.example", "[2] https://b.example [x]"]],
    ["nothing", undefined, []],
  ])("reads %s", (_name, value, expected) => {
    expect(parseReferences(value)).toEqual(expected);
  });
});

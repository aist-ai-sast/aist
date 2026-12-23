const QUOTED = String.raw`'(?:[^'\\]|\\.)*'|"(?:[^"\\]|\\.)*"`;
const LIST_OF_STRINGS = new RegExp(String.raw`^\[\s*(?:(?:${QUOTED})\s*(?:,\s*(?:${QUOTED})\s*)*)?\]$`);

/**
 * A finding's references as separate lines. An importer that stores a list writes it as one line of quoted
 * strings, `['a', "b"]`; any other text, bracketed or not, is shown as it was reported.
 */
export function parseReferences(value?: string | null): string[] {
  const text = (value ?? "").trim();
  const items = LIST_OF_STRINGS.test(text)
    ? (text.match(new RegExp(QUOTED, "g")) ?? []).map((item) => item.slice(1, -1).replace(/\\(['"\\/])/g, "$1"))
    : text.split("\n");
  return items.map((item) => item.trim()).filter(Boolean);
}

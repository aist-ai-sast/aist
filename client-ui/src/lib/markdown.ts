import DOMPurify from "dompurify";
import { Marked, marked, type MarkedExtension } from "marked";

marked.setOptions({
  breaks: true,
  gfm: true,
});

/** HTML stays the text it was typed as, and an image becomes a link to it. */
const message: MarkedExtension = {
  breaks: true,
  gfm: true,
  tokenizer: { html: () => undefined, tag: () => undefined },
  renderer: {
    image(href, title, text) {
      return this.link?.(href, title, text) ?? false;
    },
  },
};
const written = new Marked(message);
/** A person types a backslash to be read, as in a path or a pattern, rather than to escape what follows. */
const typedByHand = new Marked(message, {
  tokenizer: { escape: () => undefined, br: (source) => source.startsWith("\\") ? undefined : false },
});

/** Formatting a longer message can take the page seconds, in which nothing on it responds. */
const LONGEST_FORMATTED = 20_000;

function literal(value: string): string {
  const text = document.createElement("span");
  text.textContent = value;
  return text.innerHTML;
}

/** Sanitized HTML that loads nothing; undefined for text too long or too deeply nested to format. */
function formatted(value: string, render: (value: string) => string): string | undefined {
  if (value.length > LONGEST_FORMATTED) return undefined;
  try {
    return DOMPurify.sanitize(render(value), { FORBID_TAGS: ["img"] });
  } catch (error) {
    if (error instanceof RangeError) return undefined;
    throw error;
  }
}

/**
 * Renders a chat message: it shows no HTML of its own, loads nothing, and its links open in another tab.
 * `typed` is for a person's message, whose backslashes are kept. A message too long or too deeply nested to format
 * is shown whole as plain text.
 */
export function renderMarkdownMessage(value: string, { typed = false } = {}): string {
  const html = formatted(value, (text) => (typed ? typedByHand : written).parse(text) as string);
  if (html === undefined) return `<p>${value.split("\n").map(literal).join("<br>")}</p>`;
  const body = document.createElement("div");
  body.innerHTML = html;
  body.querySelectorAll("a").forEach((link) => {
    link.target = "_blank";
    link.rel = "noopener noreferrer";
  });
  return body.innerHTML;
}

/**
 * Renders a full markdown block (paragraphs, lists) to sanitized HTML. `headingOffset` lowers the text's own
 * headings, so that text shown under a section heading stays inside that section's outline.
 */
export function renderMarkdownBlock(value: string, headingOffset = 0): string {
  const tokens = marked.lexer(value);
  marked.walkTokens(tokens, (token) => {
    if (token.type === "heading") token.depth = Math.min(6, token.depth + headingOffset);
  });
  return DOMPurify.sanitize(marked.parser(tokens));
}

/**
 * Renders a single line of markdown (inline code, emphasis) with no wrapping <p>. Like a message, it shows no HTML of
 * its own, loads nothing, and is plain text when it cannot be formatted.
 */
export function renderMarkdownInline(value: string): string {
  return formatted(value, (text) => written.parseInline(text) as string) ?? literal(value);
}

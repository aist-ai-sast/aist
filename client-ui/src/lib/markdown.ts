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

function unformatted(value: string): string {
  const text = document.createElement("p");
  text.append(...value.split("\n").flatMap((line, index) => index ? [document.createElement("br"), line] : [line]));
  return text.outerHTML;
}

/**
 * Renders a chat message: it shows no HTML of its own, loads nothing, and its links open in another tab.
 * `typed` is for a person's message, whose backslashes are kept. A message too long or too deeply nested to format
 * is shown whole as plain text.
 */
export function renderMarkdownMessage(value: string, { typed = false } = {}): string {
  if (value.length > LONGEST_FORMATTED) return unformatted(value);
  const body = document.createElement("div");
  try {
    body.innerHTML = DOMPurify.sanitize((typed ? typedByHand : written).parse(value) as string, { FORBID_TAGS: ["img"] });
  } catch (error) {
    if (error instanceof RangeError) return unformatted(value);
    throw error;
  }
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

/** Renders a single line of markdown (inline code, emphasis) with no wrapping <p>. */
export function renderMarkdownInline(value: string): string {
  return DOMPurify.sanitize(marked.parseInline(value) as string);
}

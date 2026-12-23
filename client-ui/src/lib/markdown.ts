import DOMPurify from "dompurify";
import { marked } from "marked";

marked.setOptions({
  breaks: true,
  gfm: true,
});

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

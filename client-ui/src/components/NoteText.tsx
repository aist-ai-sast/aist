import { renderMarkdownMessage } from "../lib/markdown";

/** A comment on a finding, whoever wrote it: formatted as Markdown, with any HTML in it shown as text. */
export default function NoteText({ value, className = "" }: { value: string; className?: string }) {
  return (
    <div
      className={`aist-markdown ${className}`}
      dangerouslySetInnerHTML={{ __html: renderMarkdownMessage(value, { typed: true }) }}
    />
  );
}

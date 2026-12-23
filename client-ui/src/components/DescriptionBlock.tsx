import { renderMarkdownBlock } from "../lib/markdown";

type DescriptionBlockProps = {
  value?: string | null;
  /** The text sits under a section heading (h2) of its own. */
  nested?: boolean;
};

export default function DescriptionBlock({ value, nested = false }: DescriptionBlockProps) {
  if (!value) {
    return <div className="text-sm text-slate-400">No description provided.</div>;
  }

  const html = renderMarkdownBlock(value, nested ? 2 : 0);
  return (
    <div
      className="aist-markdown text-sm text-slate-200"
      dangerouslySetInnerHTML={{ __html: html }}
    />
  );
}

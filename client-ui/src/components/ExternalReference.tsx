type Props = { value: string; className: string; compact?: boolean };

export default function ExternalReference({ value, className, compact }: Props) {
  const text = <span className="break-all">{value}</span>;
  let url: URL;
  try {
    url = new URL(value);
  } catch {
    return text;
  }
  if (url.protocol !== "http:" && url.protocol !== "https:") return text;
  return (
    <a href={url.href} target="_blank" rel="noopener noreferrer" title={value} className={className}>
      {compact ? url.hostname.replace(/^www\./, "") : value}
    </a>
  );
}

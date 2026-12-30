import type { ReactNode } from "react";

export type FindingIcon = (props: { className?: string }) => JSX.Element;

/** One outline style for every icon on a finding; the text beside an icon carries its meaning. */
function icon(shape: ReactNode): FindingIcon {
  return function Icon({ className = "h-3.5 w-3.5" }) {
    return (
      <svg viewBox="0 0 24 24" className={`shrink-0 ${className}`} fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
        {shape}
      </svg>
    );
  };
}

export const OverviewIcon = icon(
  <>
    <rect x="3.5" y="3.5" width="17" height="17" rx="2.5" />
    <line x1="7" y1="8.5" x2="17" y2="8.5" />
    <line x1="7" y1="12" x2="17" y2="12" />
    <line x1="7" y1="15.5" x2="13" y2="15.5" />
  </>,
);

export const AiIcon = icon(
  <>
    <path d="M12 3v3M12 18v3M3 12h3M18 12h3M5.6 5.6l2.1 2.1M16.3 16.3l2.1 2.1M5.6 18.4l2.1-2.1M16.3 7.7l2.1-2.1" />
    <circle cx="12" cy="12" r="3" />
  </>,
);

export const CodeEvidenceIcon = icon(
  <>
    <polyline points="8 6 3 12 8 18" />
    <polyline points="16 6 21 12 16 18" />
  </>,
);

export const NotesIcon = icon(
  <>
    <path d="M20 15a2 2 0 0 1-2 2H8l-4 4V5a2 2 0 0 1 2-2h12a2 2 0 0 1 2 2z" />
  </>,
);

export const HistoryIcon = icon(
  <>
    <circle cx="12" cy="12" r="9" />
    <polyline points="12 7 12 12 15.5 14" />
  </>,
);

export const WorkItemsIcon = icon(
  <>
    <rect x="3.5" y="5.5" width="17" height="15" rx="2" />
    <line x1="3.5" y1="10" x2="20.5" y2="10" />
    <line x1="8" y1="3" x2="8" y2="7" />
    <line x1="16" y1="3" x2="16" y2="7" />
  </>,
);

export const ImpactIcon = icon(
  <>
    <path d="M12 4 2.8 19.5h18.4L12 4Z" /><line x1="12" y1="10" x2="12" y2="14" /><line x1="12" y1="17" x2="12.01" y2="17" />
  </>,
);

export const MitigationIcon = icon(
  <>
    <path d="M12 3 5 6v5c0 4.6 2.9 8.3 7 10 4.1-1.7 7-5.4 7-10V6l-7-3Z" /><polyline points="9 12 11.2 14.2 15 10" />
  </>,
);

export const DetailsIcon = icon(
  <>
    <line x1="9" y1="6" x2="20" y2="6" /><line x1="9" y1="12" x2="20" y2="12" /><line x1="9" y1="18" x2="20" y2="18" /><path d="M4.5 6h.01M4.5 12h.01M4.5 18h.01" />
  </>,
);

export const FileIcon = icon(
  <>
    <path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8l-5-5Z" /><path d="M14 3v5h5" />
  </>,
);

export const GlobeIcon = icon(
  <>
    <circle cx="12" cy="12" r="9" /><path d="M3 12h18M12 3c2.5 2.6 3.7 5.6 3.7 9s-1.2 6.4-3.7 9c-2.5-2.6-3.7-5.6-3.7-9S9.5 5.6 12 3Z" />
  </>,
);

export const ParameterIcon = icon(
  <>
    <path d="M4 7h9M17 7h3M4 17h3M11 17h9" /><circle cx="15" cy="7" r="2" /><circle cx="9" cy="17" r="2" />
  </>,
);

export const GaugeIcon = icon(
  <>
    <path d="M4 18a9 9 0 1 1 16 0" /><path d="m12 14 4-5" />
  </>,
);

export const ShieldIcon = icon(
  <>
    <path d="M12 3 5 6v5c0 4.6 2.9 8.3 7 10 4.1-1.7 7-5.4 7-10V6l-7-3Z" />
  </>,
);

export const LinkIcon = icon(
  <>
    <path d="M10 14a4 4 0 0 0 5.7 0l3-3a4 4 0 0 0-5.7-5.7l-1 1" /><path d="M14 10a4 4 0 0 0-5.7 0l-3 3a4 4 0 0 0 5.7 5.7l1-1" />
  </>,
);

export const LineIcon = icon(<path d="M9 4 7 20M17 4l-2 16M4 9h16M4 15h16" />);

export const RetestIcon = icon(
  <>
    <path d="M20 11a8 8 0 0 0-14.3-4L3 9.5M3 4v5.5h5.5" />
    <path d="M4 13a8 8 0 0 0 14.3 4l2.7-2.5M21 20v-5.5h-5.5" />
  </>,
);

export const RequestIcon = icon(
  <>
    <polyline points="4 17 10 11 4 5" />
    <line x1="12" y1="19" x2="20" y2="19" />
  </>,
);

export const ResponseIcon = icon(
  <>
    <polyline points="9 10 4 15 9 20" />
    <path d="M20 4v7a4 4 0 0 1-4 4H4" />
  </>,
);

export const MeaningIcon = icon(
  <>
    <path d="M9 18h6M10 21h4" />
    <path d="M12 3a6 6 0 0 0-3.6 10.8c.7.5 1.1 1.3 1.1 2.2h5c0-.9.4-1.7 1.1-2.2A6 6 0 0 0 12 3z" />
  </>,
);

export const MissingIcon = icon(
  <>
    <circle cx="12" cy="12" r="9" />
    <line x1="12" y1="8" x2="12" y2="13" />
    <line x1="12" y1="16" x2="12.01" y2="16" />
  </>,
);

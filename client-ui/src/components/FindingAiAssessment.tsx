import type { AIResponse } from "../types";
import AiFixPanel from "./AiFixPanel";
import DescriptionBlock from "./DescriptionBlock";
import ExternalReference from "./ExternalReference";

const verdictMeta: Record<NonNullable<AIResponse["verdict"]>, { label: string; className: string }> = {
  true_positive: {
    label: "True Positive",
    className: "border-danger-500/40 bg-danger-500/10 text-danger-200",
  },
  false_positive: {
    label: "False Positive",
    className: "border-emerald-500/40 bg-emerald-500/10 text-emerald-200",
  },
  uncertain: {
    label: "Uncertain",
    className: "border-amber-400/40 bg-amber-400/10 text-amber-200",
  },
};

type RiskBadge = { value: string; label: string; className: string };

function formatEpss(value?: number): RiskBadge | null {
  if (typeof value !== "number" || Number.isNaN(value)) return null;
  const pct = Math.round(value * 100);
  if (pct >= 20) return { value: `${pct}%`, label: "High",   className: "border-danger-500/40 bg-danger-500/10 text-danger-200" };
  if (pct >= 5)  return { value: `${pct}%`, label: "Medium", className: "border-amber-400/40 bg-amber-400/10 text-amber-200" };
  return           { value: `${pct}%`, label: "Low",    className: "border-emerald-500/40 bg-emerald-500/10 text-emerald-200" };
}

function formatCvss(value?: number): RiskBadge | null {
  if (typeof value !== "number" || Number.isNaN(value)) return null;
  const display = Number.isInteger(value) ? String(value) : value.toFixed(1);
  if (value >= 7) return { value: display, label: "High",   className: "border-danger-500/40 bg-danger-500/10 text-danger-200" };
  if (value >= 4) return { value: display, label: "Medium", className: "border-amber-400/40 bg-amber-400/10 text-amber-200" };
  return            { value: display, label: "Low",    className: "border-emerald-500/40 bg-emerald-500/10 text-emerald-200" };
}

function confidenceMeta(uncertaintyLevel?: number): { text: string; className: string } {
  if (typeof uncertaintyLevel !== "number" || Number.isNaN(uncertaintyLevel)) {
    return { text: "n/a", className: "border-night-500 bg-night-800 text-slate-300" };
  }
  const pct = Math.round((1 - Math.max(0, Math.min(1, uncertaintyLevel))) * 100);
  if (pct >= 70) return { text: `${pct}% confidence`, className: "border-emerald-500/40 bg-emerald-500/10 text-emerald-200" };
  if (pct >= 50) return { text: `${pct}% confidence`, className: "border-night-500 bg-night-800 text-slate-300" };
  return           { text: `${pct}% confidence`, className: "border-amber-400/40 bg-amber-400/10 text-amber-200" };
}

export default function FindingAiAssessment({ aiResponse }: { aiResponse?: AIResponse | null }) {
  return (
    <div className="mt-4 space-y-4">
      {aiResponse ? (
        <div className="space-y-4 rounded-2xl border border-night-500 bg-night-900/80 p-4 text-sm text-slate-200">
          <div className="flex flex-wrap items-center gap-2">
            {aiResponse.verdict ? (
              <span
                className={[
                  "rounded-full border px-3 py-1 text-xs font-medium",
                  verdictMeta[aiResponse.verdict].className,
                ].join(" ")}
              >
                {verdictMeta[aiResponse.verdict].label}
              </span>
            ) : null}
            {(() => {
              const cm = confidenceMeta(aiResponse.uncertaintyLevel);
              return (
                <span className={`rounded-full border px-3 py-1 text-xs font-medium ${cm.className}`}>
                  {cm.text}
                </span>
              );
            })()}
          </div>

          {typeof aiResponse.uncertaintyLevel === "number" && aiResponse.uncertaintyLevel > 0.5 ? (
            <div className="flex items-center gap-2 rounded-xl border border-amber-400/30 bg-amber-400/5 px-3 py-2 text-xs text-amber-200">
              <svg viewBox="0 0 24 24" className="h-4 w-4 shrink-0" aria-hidden="true" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                <path d="M10.29 3.86 1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z" />
                <line x1="12" y1="9" x2="12" y2="13" />
                <line x1="12" y1="17" x2="12.01" y2="17" />
              </svg>
              Low confidence — manual review recommended
            </div>
          ) : null}

          {aiResponse.title ? (
            <div className="text-base font-semibold text-white">{aiResponse.title}</div>
          ) : null}

          <div>
            <div className="text-xs uppercase tracking-[0.2em] text-slate-400">Summary</div>
            <div className="mt-2 rounded-xl border border-night-500 bg-night-800/70 px-4 py-3 leading-relaxed text-slate-200">
              <DescriptionBlock value={aiResponse.reasoning} />
            </div>
          </div>

          <div>
            <div className="text-xs uppercase tracking-[0.2em] text-slate-400">Risk Signals</div>
            <div className="mt-2 grid gap-2 sm:grid-cols-3">
              {([
                { label: "Exploit Probability", badge: formatEpss(aiResponse.epssScore), sub: "next 30 days" },
                { label: "Impact",              badge: formatCvss(aiResponse.impactScore),        sub: "CVSS subscore" },
                { label: "Exploitability",      badge: formatCvss(aiResponse.exploitabilityScore), sub: "CVSS subscore" },
              ] as const).map(({ label, badge, sub }) => (
                <div key={label} className="rounded-xl border border-night-500 bg-night-800 px-3 py-2 text-xs">
                  <div className="text-slate-400">{label}</div>
                  {badge ? (
                    <div className="mt-1 flex items-center gap-1.5">
                      <span className="text-sm font-semibold text-white">{badge.value}</span>
                      <span className={`rounded-full border px-1.5 py-0.5 text-[10px] font-medium ${badge.className}`}>{badge.label}</span>
                    </div>
                  ) : (
                    <div className="mt-1 text-sm font-semibold text-white">n/a</div>
                  )}
                  <div className="mt-0.5 text-[10px] text-slate-500">{sub}</div>
                </div>
              ))}
            </div>
          </div>

          {aiResponse.references?.length ? (
            <div>
              <div className="text-xs uppercase tracking-[0.2em] text-slate-400">References</div>
              <div className="mt-2 flex flex-wrap gap-2">
                {aiResponse.references.map((ref) => (
                  <ExternalReference
                    key={ref}
                    value={ref}
                    compact
                    className="rounded-full border border-night-500 bg-night-800 px-2.5 py-1 text-xs text-brand-200 transition hover:border-brand-600/40 hover:text-brand-100"
                  />
                ))}
              </div>
            </div>
          ) : null}

          {aiResponse.fix ? (
            <AiFixPanel fix={aiResponse.fix} />
          ) : null}
        </div>
      ) : (
        <div className="rounded-xl border border-night-500 bg-night-900 px-4 py-3 text-sm text-slate-400">
          No AI assessment is available for this finding.
        </div>
      )}
    </div>
  );
}

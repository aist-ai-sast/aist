import { useState, type ReactNode } from "react";

import { renderMarkdownInline } from "../lib/markdown";
import type { ReproductionStep } from "../types";
import DescriptionBlock from "./DescriptionBlock";
import { MeaningIcon, MissingIcon, RequestIcon, ResponseIcon, type FindingIcon } from "./findingIcons";

type StepsToReproduceProps = {
  steps?: ReproductionStep[];
  /** The steps as their report wrote them, shown when it gave no structured ones. */
  text?: string | null;
  /** What was missing to verify the finding in full. */
  missing?: string[];
};

function CopyButton({ text }: { text: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <button
      type="button"
      className="absolute right-2 top-2 rounded-md border border-white/10 bg-white/5 px-2 py-1 text-[11px] font-medium text-slate-300 transition hover:bg-white/10 hover:text-white"
      onClick={() => {
        void navigator.clipboard.writeText(text).then(() => {
          setCopied(true);
          setTimeout(() => setCopied(false), 1500);
        });
      }}
    >
      {copied ? "Copied" : "Copy"}
    </button>
  );
}

function Labeled({ label, Icon, tone, children }: { label: string; Icon: FindingIcon; tone: string; children: ReactNode }) {
  return (
    <div>
      <div className={`mb-1 flex items-center gap-1.5 text-xs font-semibold ${tone}`}>
        <Icon />
        {label}
      </div>
      {children}
    </div>
  );
}

function Prose({ text, className }: { text: string; className: string }) {
  return <div className={`text-sm ${className}`} dangerouslySetInnerHTML={{ __html: renderMarkdownInline(text) }} />;
}

function Step({ step, number }: { step: ReproductionStep; number: number }) {
  return (
    <li className="flex gap-3 rounded-xl border border-night-500 bg-night-900 p-3">
      <div className="flex h-6 w-6 shrink-0 items-center justify-center rounded-full bg-brand-600 font-mono text-xs font-bold text-night-900">
        {number}
      </div>
      <div className="flex min-w-0 flex-1 flex-col gap-3">
        <Prose text={step.action} className="text-slate-100" />
        {step.request ? (
          <Labeled label="Request" Icon={RequestIcon} tone="text-slate-400">
            <div className="relative rounded-lg border border-night-500 bg-black/30 px-3 py-2 pr-16">
              <pre className="whitespace-pre-wrap break-words font-mono text-xs leading-relaxed text-slate-100">{step.request}</pre>
              <CopyButton text={step.request} />
            </div>
          </Labeled>
        ) : null}
        {step.response ? (
          <Labeled label="Response" Icon={ResponseIcon} tone="text-emerald-400">
            <pre className="whitespace-pre-wrap break-words rounded-lg border border-emerald-500/25 bg-emerald-500/[0.06] px-3 py-2 font-mono text-xs leading-relaxed text-slate-200">{step.response}</pre>
          </Labeled>
        ) : null}
        {step.meaning ? (
          <Labeled label="What this means" Icon={MeaningIcon} tone="text-brand-500">
            <Prose text={step.meaning} className="text-slate-200" />
          </Labeled>
        ) : null}
      </div>
    </li>
  );
}

function Steps({ steps, text }: Pick<StepsToReproduceProps, "steps" | "text">) {
  if (steps?.length) {
    return (
      <ol className="flex flex-col gap-2">
        {steps.map((step, index) => <Step key={index} step={step} number={index + 1} />)}
      </ol>
    );
  }
  return (
    <div className="rounded-xl border border-night-500 bg-night-900 px-4 py-3 text-sm text-slate-400">
      {text?.trim() ? <DescriptionBlock value={text} /> : "No steps to reproduce were reported."}
    </div>
  );
}

export default function StepsToReproduce({ steps, text, missing }: StepsToReproduceProps) {
  return (
    <div className="flex flex-col gap-2">
      <Steps steps={steps} text={text} />
      {missing?.length ? (
        <div className="rounded-xl border border-amber-400/30 bg-amber-400/[0.06] p-3">
          <Labeled label="Missing for full verification" Icon={MissingIcon} tone="text-amber-400">
            <ul className="space-y-1">
              {missing.map((line, index) => <li key={index}><Prose text={line} className="text-slate-200" /></li>)}
            </ul>
          </Labeled>
        </div>
      ) : null}
    </div>
  );
}

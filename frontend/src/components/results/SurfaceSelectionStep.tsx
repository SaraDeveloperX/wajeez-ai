"use client";

import type { AnalyzeResult } from "@/types/wajeez";

interface SurfaceSelectionStepProps {
  result: AnalyzeResult;
  loading: boolean;
  error?: string | null;
  onSelect: (surfaceId: string) => void;
  onBack: () => void;
}

const confidenceLabel = (value: string) =>
  value === "high" ? "Clear scope" : value === "medium" ? "Likely scope" : "Partial scope";

export default function SurfaceSelectionStep({
  result,
  loading,
  error,
  onSelect,
  onBack,
}: SurfaceSelectionStepProps) {
  const selection = result.surface_selection;
  const choices = selection?.candidate_surfaces ?? [];
  const identity =
    result.project_brief?.what_it_does ||
    result.metadata?.description ||
    `${result.owner}/${result.repo}`;

  return (
    <main className="font-brand mx-auto w-full max-w-[960px] px-4 pb-20 pt-10 sm:px-6 sm:pt-14 lg:px-8 lg:pt-16">
      <section
        aria-labelledby="surface-selection-title"
        aria-busy={loading}
        className="rounded-[18px] border border-[var(--result-border)] bg-[var(--result-card-bg)] px-5 py-6 shadow-[0_18px_55px_color-mix(in_srgb,var(--shadow-color)_6%,transparent)] sm:px-7 sm:py-8"
      >
        <p className="text-[10.5px] font-bold uppercase tracking-[0.15em] text-[var(--result-muted)]">
          Repository scope
        </p>
        <h1
          id="surface-selection-title"
          className="mt-3 max-w-[720px] text-[27px] font-bold leading-[1.08] tracking-[-0.035em] text-[var(--result-text)] sm:text-[32px]"
        >
          Which product surface should Wajeez analyze?
        </h1>
        <p className="mt-3 max-w-[760px] text-[14px] leading-6 text-[var(--result-muted)] sm:text-[15px]">
          {identity}
        </p>
        <p className="mt-2 max-w-[760px] text-[13px] leading-5 text-[var(--bg-soft)]">
          {selection?.reason}
        </p>

        <div className="mt-7 grid gap-3 sm:grid-cols-2">
          {choices.map((choice) => {
            const primaryAnchor = choice.verified_anchors[0];
            return (
              <button
                key={choice.surface_id}
                type="button"
                disabled={loading}
                onClick={() => onSelect(choice.surface_id)}
                className="group min-h-11 rounded-[14px] border border-[var(--result-border)] bg-[var(--result-surface-soft)] px-4 py-4 text-left transition-colors hover:border-[var(--result-border-strong)] hover:bg-[var(--result-card-bg-soft)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--focus-ring)] disabled:cursor-wait disabled:opacity-60 sm:px-5"
              >
                <span className="flex items-start justify-between gap-3">
                  <span className="min-w-0">
                    <span className="block text-[15px] font-bold leading-5 text-[var(--result-text)]">
                      {choice.label}
                    </span>
                    <span className="mt-1 block text-[11px] font-semibold uppercase tracking-[0.08em] text-[var(--result-muted)]">
                      {choice.product_role}
                    </span>
                  </span>
                  <span className="shrink-0 rounded-full border border-[var(--result-border)] bg-[var(--result-card-bg)] px-2 py-1 text-[10px] font-semibold text-[var(--result-muted)]">
                    {confidenceLabel(choice.confidence)}
                  </span>
                </span>
                <span className="mt-3 block text-[12.5px] leading-5 text-[var(--result-muted)]">
                  {choice.reason}
                </span>
                {primaryAnchor ? (
                  <span className="mt-3 block truncate font-mono text-[11px] text-[var(--bg-soft)]">
                    Entry: {primaryAnchor.path}
                  </span>
                ) : null}
                <span className="mt-4 inline-flex min-h-11 items-center text-[12px] font-bold text-[var(--result-text)]">
                  Analyze this surface
                  <span aria-hidden="true" className="ms-2 transition-transform group-hover:translate-x-0.5">
                    →
                  </span>
                </span>
              </button>
            );
          })}
        </div>

        {error ? (
          <p
            role="alert"
            className="mt-4 rounded-[10px] border border-[var(--result-border)] bg-[var(--result-surface-soft)] px-3 py-2 text-[12px] leading-5 text-[var(--result-muted)]"
          >
            {error}
          </p>
        ) : null}

        <button
          type="button"
          disabled={loading}
          onClick={onBack}
          className="mt-6 inline-flex min-h-11 items-center rounded-[10px] px-3 text-[12px] font-semibold text-[var(--result-muted)] hover:bg-[var(--result-surface-soft)] hover:text-[var(--result-text)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--focus-ring)] disabled:opacity-60"
        >
          Back to repository input
        </button>
      </section>
    </main>
  );
}

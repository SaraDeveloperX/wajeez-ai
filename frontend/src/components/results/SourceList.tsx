"use client";

import { APP_COPY } from "@/lib/copy";
import type { ChatSource } from "@/types/wajeez";

interface SourceListProps {
  sources?: ChatSource[];
}


function cn(...classes: Array<string | false | null | undefined>) {
  return classes.filter(Boolean).join(" ");
}

const focusRing = cn(
  "focus-visible:outline-none",
  "focus-visible:ring-2 focus-visible:ring-[var(--focus-ring)]",
  "focus-visible:ring-offset-2 focus-visible:ring-offset-[var(--surface-1)]",
);

function sourceLabel(source: ChatSource, index: number) {
  const path = source.file_path?.trim();

  return path && path.length > 0 ? path : `source-${index + 1}`;
}

function SourceRow({
  source,
  index,
}: {
  source: ChatSource;
  index: number;
}) {
  const label = sourceLabel(source, index);
  const hasScore = typeof source.score === "number" && source.score > 0;

  return (
    <div className="grid min-w-0 grid-cols-[minmax(0,1fr)_auto] gap-3 border-t border-[var(--result-border)] py-2 first:border-t-0">
      <code
        title={label}
        dir="ltr"
        className="min-w-0 break-all font-mono text-[10.5px] font-semibold leading-[1.45] text-[var(--result-text)] sm:truncate sm:break-normal"
      >
        {label}
      </code>

      {hasScore ? (
        <span className="shrink-0 font-brand text-[10px] font-semibold leading-[1.45] text-[var(--status-neutral-muted)]">
          {source.score.toFixed(2)}
        </span>
      ) : null}
    </div>
  );
}

export default function SourceList({ sources }: SourceListProps) {
  const COPY = APP_COPY.sourceList;

  if (!Array.isArray(sources) || sources.length === 0) return null;

  const visibleSources = sources.slice(0, 8);
  const hiddenCount = Math.max(0, sources.length - visibleSources.length);

  return (
    <details className="group/source mt-3 border-t border-[var(--result-border)] pt-2.5">
      <summary
        className={cn(
          "flex min-h-11 cursor-pointer list-none items-center justify-between gap-3",
          "font-brand text-[10px] font-bold uppercase leading-none text-[var(--status-neutral-muted)]",
          "[&::-webkit-details-marker]:hidden",
          focusRing,
        )}
      >
        <span>
          {COPY.sources} ({sources.length})
        </span>

        <svg
          viewBox="0 0 20 20"
          aria-hidden="true"
          className="h-3.5 w-3.5 shrink-0 transition-transform duration-150 ease-out group-open/source:rotate-180"
          fill="none"
          stroke="currentColor"
        >
          <path
            d="m6 8 4 4 4-4"
            strokeLinecap="round"
            strokeLinejoin="round"
            strokeWidth={1.7}
          />
        </svg>
      </summary>

      <div className="mt-2 border-y border-[var(--result-border)]">
        {visibleSources.map((source, index) => (
          <SourceRow
            key={`${source.file_path ?? "source"}-${source.chunk_index ?? "chunk"}-${index}`}
            source={source}
            index={index}
          />
        ))}

        {hiddenCount > 0 ? (
          <p className="border-t border-[var(--result-border)] py-2 font-brand text-[10.5px] font-semibold leading-none text-[var(--status-neutral-muted)]">
            +{hiddenCount} {COPY.more}
          </p>
        ) : null}
      </div>
    </details>
  );
}

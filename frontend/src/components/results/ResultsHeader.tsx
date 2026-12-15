"use client";

import { APP_COPY } from "@/lib/copy";
import type { AnalyzeResult, SaveStatus } from "@/types/wajeez";
import SaveStatusBadge from "./SaveStatusBadge";

interface ResultsHeaderProps {
  result: AnalyzeResult;
  repoDescription: string;
  saveStatus: SaveStatus;
  formatNumber: (value: number) => string;
  onClear: () => void;
  coverageNotes: string[];
}

type MetadataItem = {
  label: string;
  value: string;
};

function text(value: unknown, fallback: string) {
  return typeof value === "string" && value.trim().length > 0
    ? value.trim()
    : fallback;
}

function cn(...classes: Array<string | false | null | undefined>) {
  return classes.filter(Boolean).join(" ");
}

function formatUpdatedAt(value: string | null | undefined) {
  if (!value) return "";

  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "";

  return new Intl.DateTimeFormat("en", {
    day: "numeric",
    month: "short",
    year: "numeric",
  }).format(date);
}

function RepoMark({ owner, repo }: { owner: string; repo: string }) {
  const ownerInitial = owner.charAt(0).toUpperCase() || "R";
  const repoInitial = repo.charAt(0).toUpperCase() || "P";

  return (
    <div
      aria-hidden="true"
      className={cn(
        "flex h-11 w-11 shrink-0 items-center justify-center rounded-[12px]",
        "border border-[var(--result-border)] bg-[var(--result-surface-soft)]",
        "font-brand text-[12px] font-bold tracking-[-0.01em] text-[var(--result-text)]",
      )}
    >
      {ownerInitial}
      {repoInitial}
    </div>
  );
}

function MetaDot() {
  return (
    <span
      aria-hidden="true"
      className="h-[3px] w-[3px] shrink-0 rounded-full bg-[var(--text-disabled)]"
    />
  );
}

function MetadataInline({ items }: { items: MetadataItem[] }) {
  if (items.length === 0) return null;

  return (
    <div className="mt-3 flex flex-wrap items-center gap-x-2.5 gap-y-1.5">
      {items.map((item, index) => (
        <span
          key={item.label}
          className="inline-flex min-w-0 items-center gap-2"
          title={`${item.value} ${item.label}`}
        >
          {index > 0 ? <MetaDot /> : null}

          <span className="font-brand text-[12.5px] font-medium leading-none text-[var(--result-muted)]">
            <span className="font-semibold text-[var(--result-text)]" dir="ltr">
              {item.value}
            </span>{" "}
            {item.label}
          </span>
        </span>
      ))}
    </div>
  );
}

function GithubIcon() {
  return (
    <svg
      aria-hidden="true"
      viewBox="0 0 24 24"
      className="h-3.5 w-3.5 shrink-0"
      fill="currentColor"
    >
      <path d="M12 2C6.48 2 2 6.58 2 12.25c0 4.53 2.87 8.37 6.84 9.73.5.09.68-.22.68-.49 0-.24-.01-.88-.01-1.73-2.78.62-3.37-1.37-3.37-1.37-.45-1.18-1.11-1.49-1.11-1.49-.91-.64.07-.63.07-.63 1 .07 1.53 1.06 1.53 1.06.9 1.57 2.35 1.12 2.92.86.09-.67.35-1.12.63-1.38-2.22-.26-4.55-1.14-4.55-5.06 0-1.12.39-2.03 1.03-2.75-.1-.26-.45-1.3.1-2.71 0 0 .84-.28 2.75 1.05A9.33 9.33 0 0 1 12 7c.85 0 1.7.12 2.5.34 1.9-1.33 2.74-1.05 2.74-1.05.55 1.41.2 2.45.1 2.71.64.72 1.03 1.63 1.03 2.75 0 3.93-2.34 4.8-4.57 5.05.36.32.68.94.68 1.9 0 1.37-.01 2.47-.01 2.8 0 .27.18.59.69.49A10.1 10.1 0 0 0 22 12.25C22 6.58 17.52 2 12 2Z" />
    </svg>
  );
}

function RefreshIcon() {
  return (
    <svg
      aria-hidden="true"
      viewBox="0 0 20 20"
      className="h-3.5 w-3.5 shrink-0"
      fill="none"
    >
      <path
        d="M15.25 6.75A5.75 5.75 0 0 0 5.1 5.1L3.75 6.45m0 0V3.75m0 2.7h2.7m-1.7 6.8A5.75 5.75 0 0 0 14.9 14.9l1.35-1.35m0 0v2.7m0-2.7h-2.7"
        stroke="currentColor"
        strokeWidth="1.65"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
    </svg>
  );
}

const focusRing = cn(
  "focus-visible:outline-none",
  "focus-visible:ring-2 focus-visible:ring-[var(--focus-ring)]",
  "focus-visible:ring-offset-2 focus-visible:ring-offset-[var(--surface-1)]",
);

const actionClass = cn(
  "inline-flex h-11 min-w-0 items-center justify-center gap-2 rounded-[11px]",
  "border border-[var(--result-border)] bg-[var(--result-card-bg)] px-3.5",
  "font-brand text-[12px] font-semibold leading-none text-[var(--result-muted)]",
  "whitespace-nowrap transition-[background-color,color,border-color,box-shadow] duration-150",
  "hover:border-[var(--result-border-strong)] hover:bg-[var(--result-surface-soft)] hover:text-[var(--result-text)] active:translate-y-px",
  focusRing,
);

const githubActionClass = cn(
  actionClass,
  "text-[var(--result-text)]",

);

export default function ResultsHeader({
  result,
  repoDescription,
  saveStatus,
  formatNumber,
  onClear,
  coverageNotes,
}: ResultsHeaderProps) {
  const COPY = APP_COPY.resultsHeader;
  const owner = text(result.owner, "repository");
  const repo = text(result.repo, "analysis");
  const repoName = `${owner}/${repo}`;
  const metadata = result.metadata;

  const updatedAt = formatUpdatedAt(metadata?.updated_at);

  const rawMetaItems: Array<MetadataItem | null> = [
    metadata?.language
      ? { label: COPY.metadata.language, value: metadata.language }
      : null,
    typeof metadata?.stars === "number"
      ? { label: COPY.metadata.stars, value: formatNumber(metadata.stars) }
      : null,
    typeof metadata?.forks === "number"
      ? { label: COPY.metadata.forks, value: formatNumber(metadata.forks) }
      : null,
    metadata?.default_branch
      ? { label: COPY.metadata.branch, value: metadata.default_branch }
      : null,
    updatedAt ? { label: COPY.metadata.updated, value: updatedAt } : null,
  ];

  const metaItems = rawMetaItems.filter(
    (item): item is MetadataItem => item !== null,
  );

  return (
    <header
      className={cn(
        "border-b border-[var(--result-border)] bg-[var(--result-card-bg)]",

      )}
    >
      <div className="px-5 py-4 sm:px-6 sm:py-5 lg:px-7">
        <div className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_auto] lg:items-start lg:gap-6">
          <div className="min-w-0">
            <div className="flex min-w-0 items-start gap-3.5">
              <RepoMark owner={owner} repo={repo} />

              <div className="min-w-0 flex-1">
                <div className="flex min-w-0 flex-wrap items-center gap-2">
                  <span className="font-brand text-[10px] font-bold uppercase leading-none tracking-[0.15em] text-[var(--result-label)]">
                    {COPY.eyebrow}
                  </span>

                  <SaveStatusBadge status={saveStatus} />
                </div>

                <h1
                  className="mt-2 max-w-[760px] break-words font-brand text-[28px] font-bold leading-[1.06] tracking-[-0.04em] text-[var(--result-text)] sm:text-[30px] lg:text-[31px]"
                  title={repoName}
                >
                  <span dir="ltr">{repoName}</span>
                </h1>

                <p dir="auto" className="mt-2 max-w-[760px] font-brand text-[14.5px] leading-[1.6] text-[var(--result-muted)] [unicode-bidi:plaintext] sm:text-[15px]">
                  {text(repoDescription, COPY.fallbackDescription)}
                </p>

                <MetadataInline items={metaItems} />
              </div>
            </div>
          </div>

          <div
            className="grid grid-cols-2 gap-2 lg:flex lg:w-auto lg:items-center lg:justify-end"
            aria-label={COPY.controlsLabel}
          >
            <button type="button" onClick={onClear} className={actionClass}>
              <RefreshIcon />
              {COPY.newAnalysis}
            </button>

            {metadata?.html_url ? (
              <a
                href={metadata.html_url}
                target="_blank"
                rel="noopener noreferrer"
                aria-label={COPY.githubLabel}
                className={githubActionClass}
              >
                <GithubIcon />
                <span>{COPY.github}</span>
              </a>
            ) : null}
          </div>
        </div>
      </div>

      {coverageNotes[0] ? (
        <aside
          aria-label={APP_COPY.resultsPage.analysisCoverageLabel}
          className="mx-5 mb-4 rounded-[12px] bg-[var(--result-surface-soft)] px-4 py-3 sm:mx-6 lg:mx-7"
        >
          <div className="grid gap-1 sm:grid-cols-[130px_minmax(0,1fr)] sm:gap-4">
            <p className="font-brand text-[10px] font-bold uppercase leading-5 tracking-[0.14em] text-[var(--result-label)]">
              {APP_COPY.resultsPage.analysisCoverageTitle}
            </p>

            <div className="min-w-0">
              <p dir="auto" className="font-brand text-[12.5px] leading-5 text-[var(--result-text)] [unicode-bidi:plaintext]">
                {coverageNotes[0]}
              </p>
              {coverageNotes[1] ? (
                <p dir="auto" className="mt-1 font-brand text-[11.5px] leading-5 text-[var(--result-muted)] [unicode-bidi:plaintext]">
                  {coverageNotes[1]}
                </p>
              ) : null}
            </div>
          </div>
        </aside>
      ) : null}
    </header>
  );
}

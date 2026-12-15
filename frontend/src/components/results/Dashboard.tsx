"use client";

import { useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { APP_COPY } from "@/lib/copy";
import { gsap } from "gsap";
import type { DashboardRepo } from "@/types/wajeez";
import "./history.css";
import Image from "next/image";

interface DashboardProps {
  dashboardRepos: DashboardRepo[];
  loadingDashboard: boolean;
  dashboardError?: string | null;
  openingRepoId?: string | null;
  onRefresh: () => void;
  onOpenSavedAnalysis: (repo: DashboardRepo) => void;
  onCreateAnalysis: () => void;
  formatNumber: (value: number) => string;
  formatDate: (value: string | null) => string;
}

type DashboardRepoWithDates = DashboardRepo & {
  analyzed_at?: string | null;
  analysis_created_at?: string | null;
  saved_at?: string | null;
  created_at?: string | null;
};

function useDashboardCopy() {
  return APP_COPY.dashboard;
}

function cn(...classes: Array<string | false | null | undefined>) {
  return classes.filter(Boolean).join(" ");
}

const focusRing = [
  "focus-visible:outline-none",
  "focus-visible:ring-2 focus-visible:ring-[var(--focus-ring)]",
  "focus-visible:ring-offset-2 focus-visible:ring-offset-[var(--surface-1)]",
].join(" ");

const buttonBase = [
  "inline-flex h-11 shrink-0 cursor-pointer items-center justify-center rounded-[12px] px-4",
  "font-brand text-[13px] font-semibold leading-none whitespace-nowrap",
  "transition-[border-color,background-color,color,box-shadow] duration-150",
  focusRing,
].join(" ");

function SecondaryButton({
  children,
  onClick,
  disabled,
  busy,
  className,
}: {
  children: ReactNode;
  onClick: () => void;
  disabled?: boolean;
  busy?: boolean;
  className?: string;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      disabled={disabled}
      aria-busy={busy}
      className={cn(
        buttonBase,
        "border border-[var(--border-soft)] bg-[var(--bg-card)] text-[var(--text-main)] shadow-none",
        "hover:border-[var(--border-strong)] hover:bg-[var(--status-neutral-bg)] hover:text-[var(--text-heading)]",
        "disabled:pointer-events-none disabled:opacity-55",
        className,
      )}
    >
      {children}
    </button>
  );
}

function PrimaryButton({
  children,
  onClick,
  className,
}: {
  children: ReactNode;
  onClick: () => void;
  className?: string;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      className={cn(
        buttonBase,
        "bg-[var(--button-bg)] text-[var(--button-text)] shadow-[var(--result-shadow-quiet)]",
        "hover:bg-[var(--button-bg-hover)] active:translate-y-px",
        className,
      )}
    >
      {children}
    </button>
  );
}

function RefreshButton({
  loadingDashboard,
  onRefresh,
  className,
}: {
  loadingDashboard: boolean;
  onRefresh: () => void;
  className?: string;
}) {
  const COPY = useDashboardCopy();

  return (
    <SecondaryButton
      onClick={onRefresh}
      disabled={loadingDashboard}
      busy={loadingDashboard}
      className={className}
    >
      {loadingDashboard ? (
        <span
          aria-hidden="true"
          className="me-1.5 h-3 w-3 rounded-full border border-current border-t-transparent"
        />
      ) : null}
      {loadingDashboard ? COPY.refreshing : COPY.refresh}
    </SecondaryButton>
  );
}

function DashboardHeader({
  savedCount,
  loadingDashboard,
  onRefresh,
  onCreateAnalysis,
}: {
  savedCount: number;
  loadingDashboard: boolean;
  onRefresh: () => void;
  onCreateAnalysis: () => void;
}) {
  const COPY = useDashboardCopy();
  const hasSavedAnalyses = savedCount > 0;

  return (
    <header data-gsap-history-header className="pb-4 sm:pb-5">
      <div className="grid gap-5 lg:grid-cols-[minmax(0,1fr)_auto] lg:items-end lg:gap-8">
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-x-3 gap-y-1.5">
            <span className="font-brand text-[10.5px] font-bold uppercase leading-none tracking-[0.16em] text-[var(--text-muted)]">
              {COPY.eyebrow}
            </span>

          </div>

          <h1
            id="saved-briefs-title"
            className="mt-3 font-brand text-[28px] font-bold leading-[1.06] tracking-[-0.038em] text-[var(--text-heading)] sm:text-[30px]"
          >
            {COPY.title}
            <span className="history-count">{savedCount} {COPY.countLabel}</span>
          </h1>

          <p className="mt-2 max-w-[620px] font-brand text-[13.5px] leading-[1.65] text-[var(--text-muted)] sm:text-[14.5px]">
            {COPY.subtitle}
          </p>
        </div>

        {hasSavedAnalyses ? (
          <div className="flex w-full gap-2 sm:w-auto sm:items-center">
            <RefreshButton
              loadingDashboard={loadingDashboard}
              onRefresh={onRefresh}
              className="flex-1 sm:flex-none sm:min-w-[104px]"
            />

            <PrimaryButton
              onClick={onCreateAnalysis}
              className="flex-1 sm:flex-none sm:min-w-[154px]"
            >
              {COPY.newAnalysis}
            </PrimaryButton>
          </div>
        ) : null}
      </div>
    </header>
  );
}

function normalizeDisplayDate(value: string, unknownDate: string) {
  const normalized = value.trim();

  if (
    !normalized ||
    normalized === "-" ||
    normalized.toLowerCase() === "invalid date"
  ) {
    return unknownDate;
  }

  return normalized;
}

function getAnalysisDateValue(repo: DashboardRepo) {
  const repoWithDates = repo as DashboardRepoWithDates;

  return (
    repoWithDates.analyzed_at ||
    repoWithDates.analysis_created_at ||
    repoWithDates.saved_at ||
    repoWithDates.created_at ||
    repo.updated_at ||
    null
  );
}

function MetaDot() {
  return (
    <span
      aria-hidden="true"
      className="inline-block h-[3px] w-[3px] rounded-full bg-[var(--text-disabled)]"
    />
  );
}

function RepoMeta({
  language,
  stars,
  forks,
}: {
  language: string | null;
  stars: string;
  forks: string;
}) {
  const COPY = useDashboardCopy();
  const items = [
    language?.trim() || null,
    stars + " " + COPY.stars,
    forks + " " + COPY.forks,
  ].filter((item): item is string => Boolean(item));

  return (
    <div className="mt-1.5 flex flex-wrap items-center gap-x-2 gap-y-1 font-brand text-[11.5px] font-medium text-[var(--text-muted)]">
      {items.map((item, index) => (
        <span key={item} className="inline-flex items-center gap-2">
          {index > 0 ? <MetaDot /> : null}
          <span>{item}</span>
        </span>
      ))}
    </div>
  );
}

function analyzedDateParts(value: string) {
  const match = value.match(/^(.*\b\d{4}),\s*(\d{1,2}:\d{2}\s*[AP]M)$/i);

  return match
    ? { date: match[1], time: match[2] }
    : { date: value, time: "" };
}

function AnalyzedDate({ value }: { value: string }) {
  const COPY = useDashboardCopy();
  const { date, time } = analyzedDateParts(value);

  return (
    <span className="history-date min-w-0 font-brand text-[11.5px] font-medium leading-5 text-[var(--text-muted)]">
      <span className="md:hidden">
        <span className="font-semibold text-[var(--text-muted)]">
          {COPY.analyzedLabel}
        </span>{" "}
        <span>{date}</span>
        {time ? (
          <span className="inline-block whitespace-nowrap">
            {" "}<span aria-hidden="true">&middot;</span>{" "}{time}
          </span>
        ) : null}
      </span>

      <span className="hidden md:block">
        <span className="block">
          {date}
        </span>
        {time ? <span className="block">{time}</span> : null}
      </span>
    </span>
  );
}

function OwnerAvatar({ owner }: { owner: string }) {
  const [failedOwner, setFailedOwner] = useState<string | null>(null);
  const available = /^[a-z\d](?:[a-z\d-]{0,37}[a-z\d])?$/i.test(owner) && failedOwner !== owner;
  return <span className="history-avatar" aria-hidden="true">
    {available ? <Image src={`https://avatars.githubusercontent.com/${encodeURIComponent(owner)}?s=72`} alt="" width={36} height={36} unoptimized onError={() => setFailedOwner(owner)} /> : (owner.charAt(0).toUpperCase() || "R")}
  </span>;
}

function RepoRow({
  repo,
  onOpenSavedAnalysis,
  formatNumber,
  formatDate,
  opening,
}: {
  repo: DashboardRepo;
  onOpenSavedAnalysis: (repo: DashboardRepo) => void;
  formatNumber: (value: number) => string;
  formatDate: (value: string | null) => string;
  opening: boolean;
}) {
  const COPY = useDashboardCopy();
  const owner = repo.owner.trim() || "unknown";
  const name = repo.repo.trim() || "repository";
  const repoName = owner + "/" + name;
  const description = repo.description?.trim();

  const analyzedAt = normalizeDisplayDate(
    formatDate(getAnalysisDateValue(repo)),
    COPY.unknownDate,
  );

  return (
    <button
      data-gsap-history-card
      data-opening={opening ? "true" : undefined}
      type="button"
      disabled={opening}
      aria-busy={opening}
      onClick={() => onOpenSavedAnalysis(repo)}
      aria-label={COPY.open + ": " + repoName}
      className={cn(
        "history-row group block w-full cursor-pointer bg-[var(--bg-card)] text-start",
        "transition-colors duration-150 hover:bg-[var(--status-neutral-bg)] active:bg-[var(--bg-soft)]",
        "disabled:cursor-wait disabled:opacity-70",
        focusRing,
      )}
    >
      <span className="history-row-content">
        <OwnerAvatar owner={repo.owner.trim()} />
        <span className="history-name line-clamp-2 min-w-0 break-words font-brand font-bold text-[var(--text-heading)]" dir="ltr" title={repoName}>
          <span className="font-medium text-[var(--text-muted)]">{owner}</span>
          <span className="text-[var(--text-muted)]"> / </span>
          <span>{name}</span>
        </span>
        {description ? <span dir="auto" className="history-description line-clamp-2 break-words font-brand text-[var(--text-muted)] [unicode-bidi:plaintext]">{description}</span> : null}
        <span className="history-metadata"><RepoMeta language={repo.language} stars={formatNumber(repo.stars)} forks={formatNumber(repo.forks)} /></span>
        <AnalyzedDate value={analyzedAt} />
        <span className="history-chevron" aria-hidden="true">
          <svg width="14" height="14" viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" strokeLinejoin="round">
            <path d="m8 5 5 5-5 5" />
          </svg>
        </span>
      </span>
    </button>
  );
}
function RepoList({
  dashboardRepos,
  onOpenSavedAnalysis,
  formatNumber,
  formatDate,
  openingRepoId,
}: {
  dashboardRepos: DashboardRepo[];
  onOpenSavedAnalysis: (repo: DashboardRepo) => void;
  formatNumber: (value: number) => string;
  formatDate: (value: string | null) => string;
  openingRepoId: string | null;
}) {
  const COPY = useDashboardCopy();

  return (
    <section
      aria-label={COPY.savedRepoAnalysesLabel}
      className="overflow-hidden rounded-[14px] border border-[var(--border-soft)] bg-[var(--bg-card)]"
    >
      <div
        aria-hidden="true"
        className="hidden"
      >
        <span className="font-brand text-[9.5px] font-bold uppercase tracking-[0.14em] text-[var(--text-muted)]">
          {COPY.repositoryColumn}
        </span>
        <span className="font-brand text-[9.5px] font-bold uppercase tracking-[0.14em] text-[var(--text-muted)]">
          {COPY.analyzed}
        </span>
        <span className="font-brand text-[9.5px] font-bold uppercase tracking-[0.14em] text-[var(--text-muted)]">
          {COPY.actionColumn}
        </span>
      </div>

      <div className="divide-y divide-[var(--border-soft)]">
        {dashboardRepos.map((repo) => (
          <RepoRow
            key={repo.id}
            repo={repo}
            onOpenSavedAnalysis={onOpenSavedAnalysis}
            formatNumber={formatNumber}
            formatDate={formatDate}
            opening={openingRepoId === repo.id}
          />
        ))}
      </div>
    </section>
  );
}

function SkeletonLine({ className }: { className: string }) {
  return (
    <span
      aria-hidden="true"
      className={cn("block rounded-[7px] bg-[var(--bg-soft)]", className)}
    />
  );
}

function SkeletonRow() {
  return (
    <div className="history-skeleton-row grid gap-2 px-4 py-3 sm:px-5 md:grid-cols-[minmax(0,1fr)_150px_64px] md:items-center md:gap-5">
      <div className="flex min-w-0 items-start gap-3">
        <div className="min-w-0 flex-1">
          <SkeletonLine className="h-5 w-full max-w-[280px]" />
          <SkeletonLine className="mt-2 h-3.5 w-full max-w-[520px]" />
          <SkeletonLine className="mt-2 h-3 w-40" />
        </div>
      </div>

      <div className="flex items-center justify-between gap-3 md:contents">
        <div>
          <SkeletonLine className="h-3 w-20" />
          <SkeletonLine className="mt-1.5 hidden h-3 w-14 md:block" />
        </div>
        <div className="md:flex md:justify-end">
          <SkeletonLine className="h-3 w-12" />
        </div>
      </div>
    </div>
  );
}
function DashboardSkeleton() {
  const COPY = useDashboardCopy();

  return (
    <section
      role="status"
      aria-label={COPY.loading}
      className="overflow-hidden rounded-[14px] border border-[var(--border-soft)] bg-[var(--bg-card)]"
    >
      <span className="sr-only">{COPY.loading}</span>
      <div className="divide-y divide-[var(--border-soft)]">
        {Array.from({ length: 5 }).map((_, index) => (
          <SkeletonRow key={index} />
        ))}
      </div>
    </section>
  );
}
function EmptyState({ onCreateAnalysis }: { onCreateAnalysis: () => void }) {
  const COPY = useDashboardCopy();

  return (
    <section
      aria-labelledby="dashboard-empty-title"
      className="history-state rounded-[14px] bg-[var(--status-neutral-bg)] px-5 py-6 sm:px-7 sm:py-7"
    >
      <div className="max-w-[520px]">
        <h2
          id="dashboard-empty-title"
          className="font-brand text-[20px] font-bold leading-tight tracking-[-0.026em] text-[var(--text-heading)] sm:text-[21px]"
        >
          {COPY.emptyTitle}
        </h2>

        <p className="mt-2 font-brand text-[14px] leading-[1.6] text-[var(--text-muted)]">
          {COPY.emptyHint}
        </p>

        <PrimaryButton
          onClick={onCreateAnalysis}
          className="mt-4 w-full sm:w-auto sm:min-w-[154px]"
        >
          {COPY.emptyAction}
        </PrimaryButton>
      </div>
    </section>
  );
}

function ErrorState({
  message,
  onRefresh,
  loadingDashboard,
}: {
  message?: string | null;
  onRefresh: () => void;
  loadingDashboard: boolean;
}) {
  const COPY = useDashboardCopy();

  return (
    <section
      role="alert"
      aria-labelledby="dashboard-error-title"
      className="history-state rounded-[18px] border border-[var(--border-soft)] bg-[var(--bg-card)] p-6 shadow-[var(--result-shadow-quiet)] sm:p-7"
    >
      <div className="max-w-[620px]">
        <h2
          id="dashboard-error-title"
          className="font-brand text-[22px] font-bold leading-tight tracking-[-0.026em] text-[var(--text-heading)]"
        >
          {COPY.errorTitle}
        </h2>

        <p className="mt-2 font-brand text-[14px] leading-[1.65] text-[var(--text-muted)]">
          {message || COPY.errorMessage}
        </p>

        <RefreshButton
          loadingDashboard={loadingDashboard}
          onRefresh={onRefresh}
          className="mt-5"
        />
      </div>
    </section>
  );
}

function StaleDataNotice({
  message,
  onRefresh,
  loadingDashboard,
}: {
  message?: string | null;
  onRefresh: () => void;
  loadingDashboard: boolean;
}) {
  const COPY = useDashboardCopy();

  return (
    <div
      role="alert"
      className="mb-4 grid gap-3 rounded-[14px] border border-[var(--border-soft)] bg-[var(--status-neutral-bg)] p-4 sm:grid-cols-[minmax(0,1fr)_auto] sm:items-center"
    >
      <div className="min-w-0">
        <p className="font-brand text-[13.5px] font-bold text-[var(--text-heading)]">
          {COPY.staleErrorTitle}
        </p>
        <p className="mt-1 font-brand text-[13px] leading-[1.55] text-[var(--text-muted)]">
          {message || COPY.staleErrorHint}
        </p>
      </div>

      <RefreshButton
        loadingDashboard={loadingDashboard}
        onRefresh={onRefresh}
        className="w-full sm:w-auto"
      />
    </div>
  );
}

export default function Dashboard({
  dashboardRepos,
  loadingDashboard,
  dashboardError = null,
  openingRepoId = null,
  onRefresh,
  onOpenSavedAnalysis,
  onCreateAnalysis,
  formatNumber,
  formatDate,
}: DashboardProps) {
  const hasRepos = dashboardRepos.length > 0;
  const showInitialLoading = loadingDashboard && !hasRepos && !dashboardError;
  const showBlockingError = Boolean(dashboardError) && !hasRepos;
  const showStaleDataNotice = Boolean(dashboardError) && hasRepos;
  const rootRef = useRef<HTMLElement | null>(null);
  const cardsAnimatedRef = useRef(false);

  useLayoutEffect(() => {
    const root = rootRef.current;
    const header = root?.querySelector<HTMLElement>(
      "[data-gsap-history-header]",
    );

    if (
      !root ||
      !header ||
      window.matchMedia("(prefers-reduced-motion: reduce)").matches
    ) {
      return;
    }

    const context = gsap.context(() => {
      gsap.fromTo(
        header,
        { autoAlpha: 0, y: 32 },
        {
          autoAlpha: 1,
          clearProps: "opacity,visibility,transform",
          duration: 0.72,
          ease: "power3.out",
          y: 0,
        },
      );
    }, root);

    return () => context.revert();
  }, []);

  useLayoutEffect(() => {
    const root = rootRef.current;

    if (
      !root ||
      cardsAnimatedRef.current ||
      showInitialLoading ||
      window.matchMedia("(prefers-reduced-motion: reduce)").matches
    ) {
      return;
    }

    const cards = Array.from(
      root.querySelectorAll<HTMLElement>("[data-gsap-history-card]"),
    ).slice(0, 8);

    if (cards.length === 0) return;

    const context = gsap.context(() => {
      gsap.fromTo(
        cards,
        { autoAlpha: 0, scale: 0.97, y: 36 },
        {
          autoAlpha: 1,
          clearProps: "opacity,visibility,transform",
          duration: 0.7,
          onComplete: () => {
            cardsAnimatedRef.current = true;
          },
          ease: "power3.out",
          scale: 1,
          stagger: 0.1,
          y: 0,
        },
      );
    }, root);

    return () => context.revert();
  }, [dashboardRepos.length, showInitialLoading]);

  return (
    <section
      ref={rootRef}
      id="saved-briefs"
      aria-labelledby="saved-briefs-title"
      aria-busy={loadingDashboard}
      className="history-page min-h-[calc(100svh-var(--navbar-height))] w-full bg-[var(--saved-bg)] text-[var(--text-main)]"
    >
      <div className="mx-auto w-full max-w-[1100px] px-4 pb-16 pt-7 sm:px-6 sm:pb-20 sm:pt-8 lg:px-8 lg:pb-24 lg:pt-9">
        <DashboardHeader
          savedCount={dashboardRepos.length}
          loadingDashboard={loadingDashboard}
          onRefresh={onRefresh}
          onCreateAnalysis={onCreateAnalysis}
        />

        <main aria-live="polite">
          {showInitialLoading ? (
            <DashboardSkeleton />
          ) : showBlockingError ? (
            <ErrorState
              message={dashboardError}
              onRefresh={onRefresh}
              loadingDashboard={loadingDashboard}
            />
          ) : !hasRepos ? (
            <EmptyState onCreateAnalysis={onCreateAnalysis} />
          ) : (
            <>
              {showStaleDataNotice ? (
                <StaleDataNotice
                  message={dashboardError}
                  onRefresh={onRefresh}
                  loadingDashboard={loadingDashboard}
                />
              ) : null}

              <RepoList
                dashboardRepos={dashboardRepos}
                onOpenSavedAnalysis={onOpenSavedAnalysis}
                formatNumber={formatNumber}
                formatDate={formatDate}
                openingRepoId={openingRepoId}
              />
            </>
          )}
        </main>
      </div>
    </section>
  );
}

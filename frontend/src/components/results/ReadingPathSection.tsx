"use client";
import CompactText from "./CompactText";

import { APP_COPY, type ReadingPathCopy } from "@/lib/copy";
import type {
  ProfessionalReadingPlanItem,
  ReadingStep,
  StartHereCategory,
  StartHereItem,
} from "@/types/wajeez";

interface ReadingPathSectionProps {
  readingPlan?: ProfessionalReadingPlanItem[] | null;
  startHere?: StartHereItem[] | null;
  steps?: ReadingStep[];
}

function cleanText(value: unknown) {
  return typeof value === "string" ? value.trim() : "";
}

function categoryLabel(category: StartHereCategory, copy: ReadingPathCopy) {
  return copy.categories[category] ?? copy.categories.supporting;
}

function categoryFromLegacy(step: ReadingStep, path: string): StartHereCategory {
  const text = `${step.title} ${step.description} ${path}`.toLowerCase();

  if (text.includes("readme") || text.includes("overview")) return "overview";

  if (
    text.includes("package.json") ||
    text.includes("config") ||
    text.includes("setup") ||
    text.includes("docker") ||
    text.includes("requirements")
  ) {
    return "setup";
  }

  if (
    text.includes("entry") ||
    text.includes("main") ||
    text.includes("route") ||
    text.includes("page")
  ) {
    return "entry_point";
  }

  if (
    text.includes("service") ||
    text.includes("flow") ||
    text.includes("api") ||
    text.includes("core")
  ) {
    return "core_flow";
  }

  return "supporting";
}

function normalizeStartHere(
  items: StartHereItem[] | null | undefined,
  copy: ReadingPathCopy,
) {
  if (!Array.isArray(items)) return [];

  return items
    .map((item, index) => ({
      ...item,
      order: Number.isFinite(item.order) ? item.order : index + 1,
      path: cleanText(item.path),
      reason: cleanText(item.reason) || copy.fallbackReason,
      what_to_notice: cleanText(item.what_to_notice) || copy.fallbackNotice,
      category: item.category ?? "supporting",
    }))
    .filter((item) => item.path.length > 0)
    .sort((a, b) => a.order - b.order)
    .slice(0, 6);
}

function normalizeProfessionalPlan(
  items: ProfessionalReadingPlanItem[] | null | undefined,
): StartHereItem[] {
  if (!Array.isArray(items)) return [];
  return items
    .map((item, index) => ({
      order: Number.isFinite(item.order) ? item.order : index + 1,
      path: cleanText(item.path),
      reason: cleanText(item.why_now),
      what_to_notice: cleanText(item.what_to_understand),
      category: item.category as StartHereCategory,
      connects_to: (item.connects_to_next ?? []).filter(Boolean),
      evidence_strength: item.confidence === "high" ? "strong" as const : "partial" as const,
    }))
    .filter((item) => item.path.length > 0)
    .sort((a, b) => a.order - b.order)
    .slice(0, 8);
}

function startHereFromLegacy(
  steps: ReadingStep[] | undefined,
  copy: ReadingPathCopy,
) {
  const items: StartHereItem[] = [];

  for (const step of steps ?? []) {
    const files = Array.isArray(step.files)
      ? step.files.map((file) => file.trim()).filter(Boolean)
      : [];

    for (const file of files) {
      if (items.some((item) => item.path === file)) continue;

      items.push({
        order: items.length + 1,
        path: file,
        reason: cleanText(step.reason) || copy.fallbackReason,
        what_to_notice:
          cleanText(step.description) ||
          cleanText(step.title) ||
          copy.fallbackNotice,
        category: categoryFromLegacy(step, file),
      });

      if (items.length >= 6) return items;
    }
  }

  return items;
}


function SectionEyebrow({ children }: { children: string }) {
  return (
    <p className="font-brand text-[10px] font-bold uppercase leading-none tracking-[0.16em] text-[var(--result-label)]">
      {children}
    </p>
  );
}

function StepRow({
  copy,
  item,
  index,
}: {
  copy: ReadingPathCopy;
  item: StartHereItem;
  index: number;
}) {
  return (
    <li className="min-w-0 border-t border-[var(--result-border)] first:border-t-0">
      <article className="grid min-w-0 grid-cols-[32px_minmax(0,1fr)] gap-3 px-2 py-[18px] sm:grid-cols-[36px_minmax(0,1fr)] sm:gap-4 sm:px-3 lg:px-4">
        <div className="relative flex justify-center">
          <span
            aria-hidden="true"
            className="relative z-[1] block bg-[var(--result-surface-soft)] pt-0.5 font-brand text-[11px] font-bold tabular-nums tracking-[0.08em] text-[var(--result-text)]"
          >
            {String(index + 1).padStart(2, "0")}
          </span>

        </div>

        <div className="min-w-0">
          <div className="flex min-w-0 flex-col gap-1.5 sm:flex-row sm:items-start sm:justify-between sm:gap-4">
            <code
              title={item.path}
              dir="ltr"
              className="min-w-0 break-normal font-mono text-[12.5px] font-bold leading-[1.5] text-[var(--result-text)] [overflow-wrap:anywhere] sm:text-[13px]"
            >
              {item.path}
            </code>

            <span className="w-fit shrink-0 font-brand text-[10.5px] font-semibold uppercase leading-5 tracking-[0.1em] text-[var(--text-muted)] sm:text-end xl:text-start">
              {categoryLabel(item.category, copy)}
            </span>
          </div>

          <p dir="auto" className="mt-2.5 max-w-[760px] font-brand text-[13.5px] font-medium leading-[1.58] text-[var(--result-text)] [unicode-bidi:plaintext]">
            <CompactText value={item.reason} limit={140} />
          </p>

          <p className="mt-1.5 max-w-[760px] font-brand text-[12.5px] leading-[1.58] text-[var(--result-muted)] sm:text-[13px]">
            <span className="me-1.5 font-semibold text-[var(--result-label)]">
              {copy.notice}:
            </span>
            <span dir="auto" className="[unicode-bidi:isolate]">
              <CompactText value={item.what_to_notice} limit={100} />
            </span>
          </p>

          {(item.connects_to ?? []).length > 0 ? (
            <p className="mt-1.5 max-w-[760px] font-brand text-[11.5px] leading-[1.55] text-[var(--result-label)]">
              Next:{" "}
              <code dir="ltr" className="font-mono text-[12px] text-[var(--result-muted)]">
                {item.connects_to?.join(" / ")}
              </code>
            </p>
          ) : null}
        </div>
      </article>
    </li>
  );
}

export default function ReadingPathSection({
  readingPlan,
  startHere,
  steps,
}: ReadingPathSectionProps) {
  const COPY = APP_COPY.readingPath;
  const professionalItems = normalizeProfessionalPlan(readingPlan);
  const focusedItems = professionalItems.length > 0
    ? professionalItems
    : normalizeStartHere(startHere, COPY);
  const visibleItems =
    focusedItems.length > 0 ? focusedItems : startHereFromLegacy(steps, COPY);

  return (
    <section className="overflow-hidden rounded-[16px] bg-[var(--result-surface-soft)]">
      <header className="grid gap-3 px-2 py-5 sm:grid-cols-[minmax(0,1fr)_auto] sm:items-end sm:px-3 lg:px-4">
        <div className="min-w-0">
          <SectionEyebrow>{COPY.eyebrow}</SectionEyebrow>

          <h2 className="mt-2 font-brand text-[23px] font-bold leading-[1.08] tracking-[-0.036em] text-[var(--result-text)] sm:text-[25px]">
            {COPY.heading}
          </h2>

          <p className="mt-2 max-w-[680px] font-brand text-[13.5px] leading-[1.65] text-[var(--result-muted)] sm:text-[14px]">
            {COPY.subtitle}
          </p>
        </div>

        {visibleItems.length > 0 ? (
          <p className="font-brand text-[11.5px] font-semibold text-[var(--result-label)]">
            <span className="text-[var(--result-text)]">{visibleItems.length}</span>{" "}
            {COPY.fileCount}
          </p>
        ) : null}
      </header>

      {visibleItems.length === 0 ? (
        <p className="border-t border-[var(--result-border)] px-2 py-5 font-brand text-[13.5px] leading-6 text-[var(--result-muted)] sm:px-3 lg:px-4">
          {COPY.empty}
        </p>
      ) : (
        <ol className="list-none border-t border-[var(--result-border)] p-0">
          {visibleItems.map((item, index) => (
            <StepRow
              key={item.path + "-" + index}
              copy={COPY}
              item={item}
              index={index}
            />
          ))}
        </ol>
      )}
    </section>
  );
}

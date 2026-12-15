"use client";
import CompactText from "./CompactText";

import { APP_COPY, type AnalysisOverviewCopy } from "@/lib/copy";
import type {
  AnalyzeResult,
  ProfessionalCapability,
  ProjectBrief,
} from "@/types/wajeez";

interface AnalysisOverviewProps {
  result: AnalyzeResult;
  repoDescription: string;
  architectureSummary: string;
}

function cn(...classes: Array<string | false | null | undefined>) {
  return classes.filter(Boolean).join(" ");
}

function cleanText(value: unknown) {
  return typeof value === "string" ? value.trim() : "";
}

function briefFromLegacy(
  { result, repoDescription, architectureSummary }: AnalysisOverviewProps,
  copy: AnalysisOverviewCopy,
): ProjectBrief | null {
  const overview = cleanText(result.ai_analysis?.overview);
  const description = cleanText(repoDescription);
  const architecture = cleanText(architectureSummary);
  const projectType = cleanText(result.structure?.project_type);
  const firstEntry = cleanText(result.structure?.entry_points?.[0]);

  const evidenceFiles = [
    ...(result.important_files_content ?? []).map((file) => file.path),
    ...(result.structure?.entry_points ?? []),
    ...(result.file_tree?.important_files ?? []),
  ]
    .map((path) => path.trim())
    .filter(
      (path, index, list) => path.length > 0 && list.indexOf(path) === index,
    )
    .slice(0, 6);

  if (!overview && !description && !architecture && !projectType) {
    return null;
  }

  const projectTypeFallback = projectType
    ? `${copy.legacyProjectTypePrefix} ${projectType}.`
    : "";
  const categorizedFallback = projectType
    ? `${copy.legacyCategorizedPrefix} ${projectType}.`
    : "";
  const startTracingFallback = firstEntry
    ? `${copy.legacyStartTracingPrefix} ${firstEntry}.`
    : copy.legacyStartHereFallback;

  return {
    what_it_does: overview || description || projectTypeFallback,
    why_it_exists: description,
    who_it_is_for: copy.legacyAudienceFallback,
    problem_it_solves: description,
    how_it_works: architecture || categorizedFallback,
    what_matters_most: startTracingFallback,
    most_important_thing: startTracingFallback,
    confidence: "medium",
    evidence_files: evidenceFiles,
  };
}

function SummaryBlock({ value }: { value: string }) {
  if (!value) return null;

  return (
    <div className="results-summary mt-4 max-w-[840px]">
      <p className="font-brand text-[10px] font-bold uppercase leading-none tracking-[0.14em] text-[var(--result-label)]">
        What this project does
      </p>

      <p dir="auto" className="mt-2 font-brand text-[17px] font-medium leading-[1.58] tracking-[-0.018em] text-[var(--result-text)] [unicode-bidi:plaintext] sm:text-[18px]">
        <CompactText value={value} />
      </p>
    </div>
  );
}

function DetailItem({
  label,
  value,
  index,
  showFull = false,
}: {
  label: string;
  value: string;
  index: number;
  showFull?: boolean;
}) {
  if (!value) return null;

  return (
    <article
      className={cn(
        "min-w-0 border-t border-[var(--result-border)] pt-3.5",
        "md:border-t-0 md:pt-0",
        index > 0 && "md:border-s md:border-[var(--result-border)] md:ps-5",
      )}
    >
      <h3 className="font-brand text-[12.5px] font-bold leading-tight text-[var(--result-text)]">
        {label}
      </h3>

      <p dir="auto" className="mt-1.5 max-w-[460px] font-brand text-[13.5px] leading-[1.58] text-[var(--result-muted)] [unicode-bidi:plaintext]">
        <CompactText value={value} limit={showFull ? 500 : undefined} />
      </p>
    </article>
  );
}

function DetailGrid({
  items,
}: {
  items: Array<{ label: string; value: string; showFull?: boolean }>;
}) {
  if (items.length === 0) return null;

  return (
    <div className="results-context">
      {items.map((item, index) => (
        <DetailItem
          key={item.label}
          label={item.label}
          value={item.value}
          index={index}
          showFull={item.showFull}
        />
      ))}
    </div>
  );
}

function CapabilityList({ items }: { items: ProfessionalCapability[] }) {
  if (items.length === 0) return null;
  return (
    <div className="mt-5 border-t border-[var(--result-border)] pt-4">
      <p className="font-brand text-[10px] font-bold uppercase leading-none tracking-[0.14em] text-[var(--result-label)]">
        Important parts & capabilities
      </p>
      <div className="results-capabilities mt-3">
        {items.map((item) => (
          <article key={item.id} className="min-w-0 rounded-[12px] bg-[var(--result-surface-soft)] px-4 py-3.5">
            <h3 className="font-brand text-[13px] font-bold leading-tight text-[var(--result-text)]">
              {item.name}
            </h3>
            <p className="mt-1.5 font-brand text-[12.5px] leading-[1.55] text-[var(--result-muted)]">
              <CompactText value={item.description} limit={110} />
            </p>
            {item.principal_flow || item.components.length > 0 ? (
              <details className="results-part-detail"><summary>Technical detail</summary><p>{item.principal_flow}</p><p>{item.components.join(" / ")}</p></details>
            ) : null}
          </article>
        ))}
      </div>
    </div>
  );
}

export default function AnalysisOverview(props: AnalysisOverviewProps) {
  const COPY = APP_COPY.analysisOverview;
  const professional = props.result.professional_analysis;
  const focusedBrief = props.result.project_brief ?? null;
  const brief = focusedBrief ?? briefFromLegacy(props, COPY);

  if (!brief) {
    return (
      <section
        aria-label={COPY.eyebrow}
        className="px-5 py-5 sm:px-7 sm:py-6 lg:px-8 lg:py-7"
      >


        <h2 className="mt-2 font-brand text-[22px] font-bold leading-tight tracking-[-0.03em] text-[var(--result-text)]">
          Understand the repository
        </h2>

        <p className="mt-3 font-brand text-[14px] leading-[1.65] text-[var(--result-muted)]">
          {COPY.empty}
        </p>
      </section>
    );
  }

  const opening = professional
    ? `${cleanText(professional.project_brief.identity)} ${cleanText(professional.project_brief.behavior)}`.trim()
    : cleanText(brief.what_it_does);

  const detailItems = professional ? [
    {
      label: "Declared purpose",
      value: cleanText(professional.project_brief.declared_purpose),
    },
    {
      label: "Who or what uses it",
      value: cleanText(professional.project_brief.users_and_triggers),
    },
    {
      label: "Runtime model",
      value: cleanText(professional.project_brief.runtime_model),
    },
    {
      label: COPY.fields.howItWorks,
      value: cleanText(professional.project_brief.execution_model),
      showFull: true,
    },
  ].filter((item) => item.value.length > 0) : [
    {
      label: COPY.fields.whyItExists,
      value: cleanText(brief.why_it_exists) || cleanText(brief.problem_it_solves),
    },
    {
      label: COPY.fields.howItWorks,
      value: cleanText(brief.how_it_works),
    },
    {
      label: COPY.fields.whatMattersMost,
      value:
        cleanText(brief.what_matters_most) ||
        cleanText(brief.most_important_thing),
    },
  ].filter((item) => item.value.length > 0);

  return (
    <section
      aria-label={COPY.eyebrow}
      className="px-5 py-5 sm:px-7 sm:py-6 lg:px-8 lg:py-7"
    >
        <header className="min-w-0">


          <h2 className="mt-2 font-brand text-[24px] font-bold leading-[1.1] tracking-[-0.035em] text-[var(--result-text)] sm:text-[26px]">
            Understand the repository
          </h2>

        </header>

        <SummaryBlock value={opening} />

        <DetailGrid items={detailItems} />

        <CapabilityList items={professional?.capabilities ?? []} />

        {professional?.limitations[0] ? (
          <p className="mt-4 border-s-2 border-[var(--result-border-strong)] ps-3 font-brand text-[11.5px] leading-[1.55] text-[var(--result-muted)]">
            <span className="font-semibold text-[var(--result-text)]">Current limitation:</span>{" "}
            {professional.limitations[0].reason}
          </p>
        ) : null}

    </section>
  );
}

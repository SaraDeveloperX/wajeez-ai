"use client";

import type {
  AnalyzeResult,
  EvidenceStrength,
  ImportantFileEvidence,
  ProfessionalImportantFile,
  ProjectBriefConfidence,
} from "@/types/wajeez";
import { APP_COPY, type AppCopy } from "@/lib/copy";

interface ImportantFilesSectionProps {
  result: AnalyzeResult;
}

type ImportantFileRow = {
  path: string;
  reason: string;
  role?: string;
  symbols: string[];
  context: string[];
  confidence?: ProjectBriefConfidence;
  grounding?: EvidenceStrength;
  wasRead?: boolean;
};

function cleanText(value: unknown) {
  return typeof value === "string" ? value.trim() : "";
}

function stateLabel(
  item: ImportantFileRow,
  copy: AppCopy["importantFiles"],
) {
  if (item.confidence === "high" || item.grounding === "strong") {
    return copy.states.strong;
  }
  if (item.confidence === "medium" || item.grounding === "partial") {
    return copy.states.partial;
  }
  if (item.wasRead) return copy.states.read;
  return copy.states.signal;
}

function professionalRow(item: ProfessionalImportantFile): ImportantFileRow {
  return {
    path: item.path.trim(),
    reason: cleanText(item.why_it_matters),
    role: cleanText(item.role).replaceAll("_", " "),
    symbols: (item.important_symbols ?? []).filter(Boolean).slice(0, 3),
    context: [...(item.principal_flows ?? []), ...(item.components ?? [])]
      .filter((value, index, list) => value && list.indexOf(value) === index)
      .slice(0, 2),
    confidence: item.confidence,
    wasRead: item.read_status === "read",
  };
}

function legacyRows(result: AnalyzeResult): ImportantFileRow[] {
  const details: ImportantFileEvidence[] = [
    ...(result.important_file_details ?? []),
    ...(result.appendix?.important_file_evidence ?? []),
  ];
  if (details.length > 0) {
    const seen = new Set<string>();
    return details.flatMap((detail) => {
      const path = cleanText(detail.path);
      if (!path || seen.has(path)) return [];
      seen.add(path);
      const signals = detail.signals ?? [];
      return [{
        path,
        reason: cleanText(detail.reason),
        role: signals.find((signal) => signal.startsWith("role:"))
          ?.slice(5)
          .replaceAll("_", " "),
        symbols: signals
          .filter((signal) => signal.startsWith("symbol:"))
          .map((signal) => signal.slice(7))
          .slice(0, 3),
        context: [],
        grounding: detail.grounding,
        wasRead: detail.was_read,
      }];
    });
  }

  return (result.file_tree?.important_files ?? []).slice(0, 10).map((path) => ({
    path,
    reason: "",
    symbols: [],
    context: [],
  }));
}

function collectRows(result: AnalyzeResult): ImportantFileRow[] {
  const professional = result.professional_analysis?.important_files ?? [];
  return professional.length > 0
    ? professional.map(professionalRow).filter((item) => item.path)
    : legacyRows(result);
}

function FileRow({
  item,
  href,
  copy,
}: {
  item: ImportantFileRow;
  href: string;
  copy: AppCopy["importantFiles"];
}) {
  return (
    <li className="results-file-row">
      <code dir="ltr" className="font-mono text-[13px] font-semibold text-[var(--result-text)]">{item.path}</code>
      <div className="min-w-0">
        {item.role ? (
          <p className="mt-1 font-brand text-[10px] font-bold uppercase tracking-[0.1em] text-[var(--result-label)]">
            {item.role}
          </p>
        ) : null}

        {item.reason ? (
          <p dir="auto" className="mt-1.5 max-w-[760px] font-brand text-[13px] leading-[1.55] text-[var(--result-muted)] [unicode-bidi:plaintext] sm:text-[13.5px]">
            {item.reason}
          </p>
        ) : null}

        {item.symbols.length > 0 || item.context.length > 0 ? (
          <div className="mt-2 flex min-w-0 flex-wrap gap-x-3 gap-y-1 font-brand text-[11px] leading-5 text-[var(--result-label)]">
            {item.symbols.length > 0 ? (
              <span>
                Symbols:{" "}
                <code dir="ltr" className="font-mono text-[10.5px] text-[var(--result-muted)]">
                  {item.symbols.join(", ")}
                </code>
              </span>
            ) : null}
            {item.context.length > 0 ? <span>{item.context.join(" / ")}</span> : null}
          </div>
        ) : null}
        <details className="mt-2 text-[11px]"><summary className="cursor-pointer py-2">Source details</summary>{stateLabel(item, copy)}</details>
      </div>
      <a href={href} target="_blank" rel="noopener noreferrer" aria-label={`Open ${item.path} on GitHub`}>Open ?</a>
    </li>
  );
}

export default function ImportantFilesSection({
  result,
}: ImportantFilesSectionProps) {
  const copy = APP_COPY.importantFiles;
  const rows = collectRows(result).slice(0, 10);

  return (
    <section aria-labelledby="important-files-heading">
      <header className="grid gap-3 px-5 py-5 sm:grid-cols-[minmax(0,1fr)_auto] sm:items-end sm:px-7 lg:px-8">
        <div className="min-w-0">
          <p className="font-brand text-[10px] font-bold uppercase leading-none tracking-[0.16em] text-[var(--result-label)]">
            {copy.eyebrow}
          </p>
          <h2 id="important-files-heading" className="mt-2 font-brand text-[22px] font-bold leading-[1.1] tracking-[-0.032em] text-[var(--result-text)] sm:text-[24px]">
            {copy.heading}
          </h2>
          <p className="mt-2 max-w-[680px] font-brand text-[13.5px] leading-[1.65] text-[var(--result-muted)] sm:text-[14px]">
            {copy.subtitle}
          </p>
        </div>

        {rows.length > 0 ? (
          <p className="font-brand text-[11.5px] font-semibold text-[var(--result-label)]">
            <span className="text-[var(--result-text)]">{rows.length}</span>{" "}
            {copy.fileCount}
          </p>
        ) : null}
      </header>

      {rows.length > 0 ? (
        <ol className="list-none p-0">
          {rows.map((item) => (
            <FileRow key={item.path} item={item} copy={copy}
              href={`https://github.com/${encodeURIComponent(result.owner)}/${encodeURIComponent(result.repo)}/blob/${encodeURIComponent(result.metadata?.default_branch || "HEAD")}/${item.path.split("/").map(encodeURIComponent).join("/")}`} />
          ))}
        </ol>
      ) : (
        <p className="border-t border-[var(--result-border)] px-5 py-5 font-brand text-[13.5px] leading-6 text-[var(--result-muted)] sm:px-7 lg:px-8">
          {copy.empty}
        </p>
      )}
    </section>
  );
}

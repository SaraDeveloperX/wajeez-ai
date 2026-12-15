"use client";

import type {
  ProfessionalTechnology,
  TechStack,
  TechnologyEvidence,
} from "@/types/wajeez";
import { APP_COPY, type AppCopy } from "@/lib/copy";

interface TechStackSectionProps {
  technologyRoles?: ProfessionalTechnology[] | null;
  techStack: TechStack | null;
}

type StackItem = {
  usageStatus?: ProfessionalTechnology["usage_status"];
  name: string;
  evidenceState?: TechnologyEvidence["evidence_state"];
  role?: string;
  configuredIn?: string[];
  usedIn?: string[];
};

type StackGroup = {
  key: string;
  label: string;
  items: StackItem[];
};

const CATEGORY_ORDER: Array<keyof Omit<TechStack, "evidence">> = [
  "frontend",
  "backend",
  "languages",
  "database",
  "ai",
  "infrastructure",
  "testing",
  "build_tools",
  "tools",
  "developer_tools",
];

function clean(value: unknown) {
  return typeof value === "string" ? value.trim() : "";
}

function stateLabel(
  state: TechnologyEvidence["evidence_state"] | undefined,
  copy: AppCopy["techStack"],
) {
  if (state === "confirmed_implementation") {
    return copy.states.confirmed_implementation;
  }
  if (state === "confirmed_manifest_config") {
    return copy.states.confirmed_manifest_config;
  }
  if (state === "dependency_only") return copy.states.dependency_only;
  if (state === "unconfirmed") return copy.states.unconfirmed;
  return "";
}

function buildGroups(
  techStack: TechStack | null,
  copy: AppCopy["techStack"],
): StackGroup[] {
  if (!techStack) return [];

  const evidence = techStack.evidence ?? [];
  const evidenceByName = new Map(
    evidence
      .filter((item) => clean(item.name))
      .map((item) => [item.name.trim().toLowerCase(), item] as const),
  );

  const groups: StackGroup[] = CATEGORY_ORDER.map((key) => {
    const values = Array.isArray(techStack[key]) ? techStack[key] : [];
    const items = values
      .map((value) => clean(value))
      .filter(
        (value, index, list) =>
          value.length > 0 && list.indexOf(value) === index,
      )
      .map((name) => ({
        name,
        evidenceState: evidenceByName.get(name.toLowerCase())?.evidence_state,
      }));

    return { key, label: copy.categories[key], items };
  }).filter((group) => group.items.length > 0);

  const represented = new Set(
    groups.flatMap((group) =>
      group.items.map((item) => item.name.toLowerCase()),
    ),
  );

  const additional = evidence
    .filter(
      (item) =>
        clean(item.name) && !represented.has(item.name.trim().toLowerCase()),
    )
    .map((item) => ({
      name: item.name.trim(),
      evidenceState: item.evidence_state,
    }));

  if (additional.length > 0) {
    groups.push({
      key: "additional",
      label: copy.categories.additional,
      items: additional,
    });
  }

  return groups;
}

function StackMatrixRow({
  category,
  item,
  rowKey,
  copy,
}: {
  category: string;
  item: StackItem;
  rowKey: string;
  copy: AppCopy["techStack"];
}) {
  const usage = item.usageStatus ? ({ implementation_confirmed: "Used in implementation", declared_runtime_dependency: "Declared runtime dependency", development_tooling: "Development / tooling", optional_configured: "Optional / configured" }[item.usageStatus]) : stateLabel(item.evidenceState, copy);

  return (
    <li
      key={rowKey}
      className="grid min-w-0 grid-cols-[88px_minmax(0,1fr)] gap-x-3 border-t border-[var(--result-border)] px-5 py-3 first:border-t-0 sm:grid-cols-[150px_minmax(0,1fr)_170px] sm:items-baseline sm:gap-x-6 sm:px-7 lg:px-8"
    >
      <span className="font-brand text-[10.5px] font-bold uppercase leading-5 tracking-[0.1em] text-[var(--result-label)]">
        {category}
      </span>

      <span dir="ltr" className="min-w-0 font-brand text-[13.5px] font-semibold leading-5 text-[var(--result-text)] [unicode-bidi:isolate]">
        {item.name}
        {item.role ? (
          <span className="mt-1 block font-brand text-[12px] font-normal leading-[1.5] text-[var(--result-muted)]">
            {item.role}
          </span>
        ) : null}
        {item.configuredIn?.length || item.usedIn?.length ? (
          <span dir="ltr" className="mt-1.5 block break-words font-mono text-[9.5px] font-medium leading-[1.45] text-[var(--result-label)] [overflow-wrap:anywhere]">
            {item.configuredIn?.length ? `Config: ${item.configuredIn.slice(0, 2).join(", ")}` : ""}
            {item.configuredIn?.length && item.usedIn?.length ? " · " : ""}
            {item.usedIn?.length ? `Used: ${item.usedIn.slice(0, 2).join(", ")}` : ""}
          </span>
        ) : null}
      </span>

      <span className="col-start-2 font-brand text-[11.5px] font-medium leading-5 text-[var(--text-muted)] sm:col-start-auto">
        {usage || "—"}
      </span>
    </li>
  );
}
export default function TechStackSection({
  technologyRoles,
  techStack,
}: TechStackSectionProps) {
  const COPY = APP_COPY.techStack;
  const professionalGroups: StackGroup[] = (technologyRoles ?? []).reduce<StackGroup[]>(
    (groups, technology) => {
      const usageStatus = technology.used_in.length
        ? technology.usage_status ?? "implementation_confirmed"
        : technology.usage_status === "development_tooling" || technology.usage_status === "optional_configured"
          ? technology.usage_status : "declared_runtime_dependency";
      const key = usageStatus === "development_tooling" ? "development_tooling"
        : usageStatus === "optional_configured" ? "optional_configured"
          : usageStatus === "declared_runtime_dependency" && technology.category === "implementation"
            ? "runtime_dependency" : technology.category || "technology";
      const existing = groups.find((group) => group.key === key);
      const item: StackItem = {
        name: technology.technology,
        role: technology.repository_role,
        configuredIn: technology.configured_in,
        usedIn: technology.used_in,
        usageStatus,
        evidenceState: technology.used_in.length ? "confirmed_implementation" : "confirmed_manifest_config",
      };
      if (existing) existing.items.push(item);
      else groups.push({
        key,
        label: key.replaceAll("_", " "),
        items: [item],
      });
      return groups;
    },
    [],
  );
  const groups = professionalGroups.length > 0
    ? professionalGroups
    : buildGroups(techStack, COPY);
  const rows = groups.flatMap((group) =>
    group.items.map((item) => ({
      category: group.label,
      item,
      rowKey: `${group.key}-${item.name}`,
    })),
  );

  return (
    <section aria-labelledby="tech-stack-heading">
      <header className="px-5 py-5 sm:px-7 lg:px-8">
        <p className="font-brand text-[10px] font-bold uppercase leading-none tracking-[0.16em] text-[var(--result-label)]">
          {COPY.eyebrow}
        </p>

        <h2
          id="tech-stack-heading"
          className="mt-2 font-brand text-[22px] font-bold leading-[1.1] tracking-[-0.032em] text-[var(--result-text)] sm:text-[24px]"
        >
          {COPY.heading}
        </h2>

        <p className="mt-2 max-w-[680px] font-brand text-[13.5px] leading-[1.65] text-[var(--result-muted)] sm:text-[14px]">
          {COPY.subtitle}
        </p>
      </header>

      {rows.length > 0 ? (
        <div className="border-t border-[var(--result-border)]">
          <div className="hidden grid-cols-[150px_minmax(0,1fr)_170px] gap-x-6 bg-[var(--result-surface-soft)] px-7 py-2.5 sm:grid lg:px-8">
            {[
              COPY.columns.category,
              COPY.columns.technology,
              COPY.columns.evidence,
            ].map((label) => (
              <span
                key={label}
                className="font-brand text-[9.5px] font-bold uppercase leading-4 tracking-[0.13em] text-[var(--result-label)]"
              >
                {label}
              </span>
            ))}
          </div>

          <ul className="list-none p-0">
            {rows.map((row) => (
              <StackMatrixRow key={row.rowKey} {...row} copy={COPY} />
            ))}
          </ul>
        </div>
      ) : (
        <p className="border-t border-[var(--result-border)] px-5 py-5 font-brand text-[13.5px] leading-6 text-[var(--result-muted)] sm:px-7 lg:px-8">
          {COPY.empty}
        </p>
      )}
    </section>
  );
}

"use client";

import { APP_COPY } from "@/lib/copy";
import type { SaveStatus } from "@/types/wajeez";

interface SaveStatusBadgeProps {
  status: SaveStatus;
}


function cn(...classes: Array<string | false | null | undefined>) {
  return classes.filter(Boolean).join(" ");
}

const baseBadgeClass = cn(
  "inline-flex h-7 shrink-0 items-center rounded-full px-3",
  "border font-brand text-[11px] font-semibold leading-none",
  "tracking-[0.01em] transition-colors duration-150",
);

const statusClass = {
  saving:
    "border-[var(--status-neutral-border)] bg-[var(--status-neutral-bg)] text-[var(--status-neutral-muted)]",
  saved:
    "border-[var(--status-neutral-border)] bg-[var(--status-neutral-bg)] text-[var(--status-neutral-text)]",
  failed:
    "border-[var(--danger-border)] bg-[var(--danger-bg)] text-[var(--danger-text)]",
  guest:
    "border-[var(--status-neutral-border)] bg-[var(--status-neutral-bg)] text-[var(--status-neutral-muted)]",
} as const;

export default function SaveStatusBadge({ status }: SaveStatusBadgeProps) {
  const COPY = APP_COPY.saveStatus;

  if (status === "idle") return null;

  const label = COPY[status];
  const title =
    status === "failed"
      ? COPY.failedTitle
      : status === "guest"
        ? COPY.guestTitle
        : undefined;

  return (
    <span
      className={cn(baseBadgeClass, statusClass[status])}
      aria-live={status === "saving" ? "polite" : undefined}
      title={title}
    >
      {label}
    </span>
  );
}

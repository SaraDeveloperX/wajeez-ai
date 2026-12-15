"use client";

import { useLayoutEffect, useRef, type FormEvent } from "react";
import { APP_COPY } from "@/lib/copy";
import { gsap } from "gsap";
import OutlineIcon from "./OutlineIcon";

interface AnalyzeInputCopy {
  repoPlaceholder?: string;
  heroPlaceholder?: string;
  analyzing?: string;
  heroLoading?: string;
  analyzeButton?: string;
  heroButton?: string;
  clearButton?: string;
  heroClear?: string;
  inputHelper?: string;
  heroReassurance?: string;
}

interface AnalyzeInputProps {
  repoUrl: string;
  setRepoUrl: (url: string) => void;
  loading: boolean;
  error: string | null;
  onAnalyze: () => void;
  onClear: () => void;
  localCopy?: AnalyzeInputCopy;
  showHelper?: boolean;
}

export default function AnalyzeInput({
  repoUrl,
  setRepoUrl,
  loading,
  error,
  onAnalyze,
  onClear,
  localCopy,
  showHelper = true,
}: AnalyzeInputProps) {
  const inputCopy = APP_COPY.analyzeInput;
  const formRef = useRef<HTMLFormElement | null>(null);
  const idleLabelRef = useRef<HTMLSpanElement | null>(null);
  const loadingLabelRef = useRef<HTMLSpanElement | null>(null);
  const previousLoadingRef = useRef(loading);

  useLayoutEffect(() => {
    const form = formRef.current;
    const visibleLabel = loading
      ? loadingLabelRef.current
      : idleLabelRef.current;

    if (!form || !visibleLabel) return;

    if (previousLoadingRef.current === loading) return;
    previousLoadingRef.current = loading;

    if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) {
      return;
    }

    const context = gsap.context(() => {
      const timeline = gsap.timeline();

      timeline.fromTo(
        form,
        { autoAlpha: 0.88, scale: 0.98, y: 16 },
        {
          autoAlpha: 1,
          clearProps: "opacity,visibility,transform",
          duration: 0.62,
          ease: "power3.out",
          scale: 1,
          y: 0,
        },
      );

      timeline.fromTo(
        visibleLabel,
        { autoAlpha: 0, y: 12 },
        {
          autoAlpha: 1,
          clearProps: "opacity,visibility,transform",
          duration: 0.42,
          ease: "power3.out",
          y: 0,
        },
        0.08,
      );
    }, form);

    return () => context.revert();
  }, [loading]);

  const value = repoUrl.trim();
  const hasValue = value.length > 0;
  const canSubmit = !loading;

  const placeholder =
    localCopy?.heroPlaceholder ??
    localCopy?.repoPlaceholder ??
    "https://github.com/owner/repo";

  const analyzeText =
    localCopy?.heroButton ?? localCopy?.analyzeButton ?? inputCopy.fallbackAnalyze;

  const loadingText =
    localCopy?.heroLoading ??
    localCopy?.analyzing ??
    inputCopy.fallbackAnalyzing;

  const buttonText = loading ? loadingText.replace(/\.+$/, "") : analyzeText;

  const clearText =
    localCopy?.heroClear ?? localCopy?.clearButton ?? inputCopy.fallbackClear;

  const helperText =
    localCopy?.heroReassurance ??
    localCopy?.inputHelper ??
    inputCopy.fallbackHelper;

  const helperId = "repository-url-helper";

  function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();

    if (!canSubmit) {
      return;
    }

    onAnalyze();
  }

  return (
    <div className="w-full">
      <form
        ref={formRef}
        onSubmit={handleSubmit}
        noValidate
        className={[
          "repository-form w-full rounded-[16px]",
          "border border-[var(--border-soft)] bg-[var(--surface-translucent)]",
          "shadow-[var(--shadow-hairline)]",
          "transition-colors duration-200",
          "focus-within:border-[var(--border-strong)] focus-within:bg-[var(--bg-input)] focus-within:shadow-[var(--shadow-input)]",
        ].join(" ")}
      >
        <div className="flex w-full flex-col gap-2 p-2 sm:flex-row sm:items-center">
          <div
            className={[
              "flex min-h-14 flex-1 items-center gap-2.5 rounded-[12px]",
              "border-0 bg-transparent px-3",
              "transition-colors duration-200",
              "sm:min-h-14 sm:px-3.5",
            ].join(" ")}
          >
            <div
              className={[
                "flex h-9 w-9 shrink-0 items-center justify-center rounded-full",
                "text-[var(--text-muted)]",
                "sm:h-9 sm:w-9",
              ].join(" ")}
              aria-hidden="true"
            >
              <OutlineIcon name="github" className="h-[17px] w-[17px] sm:h-[18px] sm:w-[18px]" />
            </div>

            <input
              dir="ltr"
              type="url"
              value={repoUrl}
              onChange={(event) => setRepoUrl(event.target.value)}
              suppressHydrationWarning
              placeholder={placeholder}
              disabled={loading}
              autoCapitalize="none"
              autoCorrect="off"
              spellCheck={false}
              autoComplete="off"
              enterKeyHint="go"
              inputMode="url"
              aria-label={inputCopy.repositoryUrlLabel}
              aria-invalid={Boolean(error)}
              aria-describedby={showHelper || error ? helperId : undefined}
              className={[
                "min-w-0 flex-1 bg-transparent",
                "font-ui text-[13px] leading-none text-[var(--text-heading)]",
                "placeholder:text-[var(--text-muted)]",
                "outline-none",
                "disabled:cursor-not-allowed disabled:opacity-70",
                "sm:text-[13.5px]",
              ].join(" ")}
            />

            {hasValue ? (
              <button
                type="button"
                onClick={onClear}
                disabled={loading}
                suppressHydrationWarning
                aria-label={clearText}
                className={[
                  "flex h-11 w-11 shrink-0 items-center justify-center rounded-full",
                  "text-[var(--text-muted)] transition-colors duration-150",
                  "hover:bg-[var(--bg-muted)] hover:text-[var(--text-heading)]",
                  "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--focus-ring)]",
                  "disabled:pointer-events-none disabled:opacity-50",
                ].join(" ")}
              >
                <OutlineIcon name="x" className="h-4 w-4" />
              </button>
            ) : null}
          </div>

          <button
            type="submit"
            disabled={!canSubmit}
            aria-busy={loading}
            suppressHydrationWarning
            className={[
              "repository-submit inline-flex h-[52px] w-full shrink-0 items-center justify-center rounded-[12px]",
              "border px-5 font-brand text-[13.5px] font-medium leading-none tracking-normal",
              "touch-manipulation select-none outline-none",
              "transition-colors duration-150",
              "focus-visible:ring-2 focus-visible:ring-[var(--focus-ring)] focus-visible:ring-offset-2 focus-visible:ring-offset-[var(--surface-1)]",
              "sm:h-14 sm:w-auto sm:min-w-[208px] sm:px-6 sm:text-[14px]",
              loading
                ? "cursor-wait border-[var(--button-bg)] bg-[var(--button-bg)] text-[var(--button-text)]"
                : canSubmit
                  ? "cursor-pointer border-[var(--button-bg)] bg-[var(--button-bg)] text-[var(--button-text)] hover:border-[var(--button-bg-hover)] hover:bg-[var(--button-bg-hover)] active:translate-y-px"
                  : "cursor-not-allowed border-[var(--border-soft)] bg-[var(--status-neutral-bg)] text-[var(--text-disabled)]",
            ].join(" ")}
          >
            <span className="inline-grid h-full grid-cols-1 grid-rows-1 place-items-center">
              <span
                ref={loadingLabelRef}
                className={[
                  "col-start-1 row-start-1 inline-flex items-center justify-center gap-2",
                  loading ? "opacity-100" : "opacity-0",
                ].join(" ")}
                aria-hidden={!loading}
              >
                <span className="inline-flex">
                  <OutlineIcon name="loader" className="h-4 w-4 animate-spin text-[var(--button-icon-text)]" />
                </span>
                <span>{buttonText}</span>
              </span>

              <span
                ref={idleLabelRef}
                className={[
                  "col-start-1 row-start-1 inline-flex items-center justify-center gap-2",
                  loading ? "opacity-0" : "opacity-100",
                ].join(" ")}
                aria-hidden={loading}
              >
                {analyzeText}
              </span>
            </span>
          </button>
        </div>
      </form>

      {showHelper ? (
        <p
          id={helperId}
          className={[
            "mt-2.5 text-center font-brand text-[12.5px] leading-5",
            error ? "text-red-500" : "text-[var(--text-muted)]",
          ].join(" ")}
          role={error ? "alert" : undefined}
        >
          {error || helperText}
        </p>
      ) : error ? (
        <p
          id={helperId}
          className="mt-2.5 text-center font-brand text-[12.5px] leading-5 text-red-500"
          role="alert"
        >
          {error}
        </p>
      ) : null}
    </div>
  );
}

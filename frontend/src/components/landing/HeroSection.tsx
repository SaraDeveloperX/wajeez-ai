import { AnalyzeInput } from "@/components/shared";
import { type LandingCopy } from "@/lib/landingCopy";

interface HeroSectionProps {
  localCopy: LandingCopy;
  navNoticeKey: string | null;
  navNotice: string | null;
  repoUrl: string;
  setRepoUrl: (url: string) => void;
  loading: boolean;
  error: string | null;
  onAnalyze: () => void;
  onClear: () => void;
}

export default function HeroSection({
  localCopy,
  navNoticeKey,
  navNotice,
  repoUrl,
  setRepoUrl,
  loading,
  error,
  onAnalyze,
  onClear,
}: HeroSectionProps) {
  const hasExamples = localCopy.heroExamples?.length > 0;

  const mobileHeroSubtitle =
    "Wajeez analyzes a repository to explain the project, show its structure and important files, and answer questions with evidence from the code.";

  return (
    <section
      id="landing-hero"
      className="relative isolate w-full overflow-hidden bg-[var(--bg-page)] text-[var(--text-main)]"
    >
      <div
        className={[
          "landing-container relative z-10 flex flex-col items-center justify-center text-center",
          "pb-16 pt-16",
          "sm:pb-20 sm:pt-20",
          "lg:pb-24 lg:pt-[92px]",
        ].join(" ")}
      >
        <div className="flex w-full max-w-[820px] flex-col items-center">
          <p
            className={[
              "mb-4 font-brand text-[10px] font-semibold uppercase leading-none",
              "tracking-[0.22em] text-[var(--text-muted)]",
              "sm:mb-[18px] sm:text-[10.5px] sm:tracking-[0.23em]",
            ].join(" ")}
          >
            {localCopy.heroEyebrow}
          </p>

          <h1
            data-gsap-hero="headline"
            aria-label={localCopy.heroHeadline}
            className={[
              "mx-auto w-full font-brand font-bold text-[var(--text-heading)]",
              "[text-wrap:balance]",
              "max-w-[370px] text-[clamp(28px,8.7vw,38px)] leading-[1.12] tracking-[-0.045em]",
              "sm:max-w-[680px] sm:text-[50px] sm:leading-[1.05] sm:tracking-[-0.048em]",
              "md:max-w-[780px] md:text-[54px] md:leading-[1.04]",
              "lg:max-w-[820px] lg:text-[56px] lg:leading-[1.035] lg:tracking-[-0.05em]",
            ].join(" ")}
          >
            <>
              <span
                aria-hidden="true"
                className="flex flex-col sm:hidden"
              >
                {localCopy.heroHeadlineMobileLines.map((line) => (
                  <span
                    key={line}
                    className="hero-reveal-line block"
                  >
                    <span
                      data-gsap-hero-line
                      className="block"
                    >
                      {line}
                    </span>
                  </span>
                ))}
              </span>

              <span
                aria-hidden="true"
                className="hidden sm:flex sm:flex-col"
              >
                {localCopy.heroHeadlineDesktopLines.map((line) => (
                  <span
                    key={line}
                    className="hero-reveal-line block"
                  >
                    <span
                      data-gsap-hero-line
                      className="block"
                    >
                      {line}
                    </span>
                  </span>
                ))}
              </span>
            </>
          </h1>

          <p
            data-gsap-hero="subtitle"
            className={[
              "mx-auto w-full font-brand font-normal text-[var(--text-muted)]",
              "[text-wrap:pretty]",
              "mt-5 max-w-[360px] text-[16px] leading-[1.65]",
              "sm:max-w-[640px] sm:text-[17px] sm:leading-[1.62]",
              "md:max-w-[720px] md:text-[18px] md:leading-[1.6]",
              "lg:max-w-[760px]",
            ].join(" ")}
          >
            <span className="sm:hidden">
              {mobileHeroSubtitle}
            </span>

            <span className="hidden sm:inline">
              {localCopy.heroSubtitle}
            </span>
          </p>
        </div>

        {navNotice ? (
          <p
            data-gsap-hero="support"
            key={navNoticeKey ?? navNotice}
            role="status"
            aria-live="polite"
            className={[
              "mt-5 rounded-full border border-[var(--border-soft)] bg-[var(--surface-translucent-soft)]",
              "px-4 py-1.5 font-brand text-[12px] leading-none text-[var(--text-muted)]",
              "shadow-none",
            ].join(" ")}
          >
            {navNotice}
          </p>
        ) : null}

        <div
          data-gsap-hero="input"
          className={[
            "relative w-full",
            "mt-8 max-w-[390px]",
            "sm:max-w-[680px]",
            "md:mt-9 md:max-w-[760px]",
            "lg:max-w-[780px]",
          ].join(" ")}
        >
          <AnalyzeInput
            repoUrl={repoUrl}
            setRepoUrl={setRepoUrl}
            loading={loading}
            error={error}
            onAnalyze={onAnalyze}
            onClear={onClear}
            localCopy={{
              ...localCopy,
              repoPlaceholder: localCopy.heroPlaceholder,
              analyzeButton: localCopy.heroButton,
              analyzing: localCopy.heroLoading,
              inputHelper: "",
              heroReassurance: "",
            }}
            showHelper={false}
          />
        </div>

        {localCopy.heroReassurance ? (
          <p
            data-gsap-hero="support"
            className={[
              "mt-3.5 font-brand text-[12px] font-medium leading-[1.4]",
              "text-[var(--text-muted)]",
              "sm:text-[12.5px]",
            ].join(" ")}
          >
            <span className="landing-reassurance-mobile sm:hidden">
              Public repositories only No account needed to analyze
            </span>
            <span className="hidden sm:inline">
              {localCopy.heroReassurance.split(/(?<=\.) /).map((sentence, index) => (
                <span key={sentence} className="landing-reassurance-sentence">
                  {index > 0 ? " " : null}{sentence}
                </span>
              ))}
            </span>
          </p>
        ) : null}

        {hasExamples ? (
          <div
            data-gsap-hero="support"
            className={[
              "mx-auto mt-5 flex w-full max-w-[390px] items-center justify-center",
              "text-center sm:max-w-none",
            ].join(" ")}
          >
            <div className="flex max-w-full flex-col items-center justify-center gap-2 sm:flex-row">
              <span
                className={[
                  "shrink-0 font-brand text-[12px] font-medium leading-[1.4]",
                  "text-[var(--text-muted)]",
                  "sm:text-[12.5px]",
                ].join(" ")}
              >
                {localCopy.heroExamplesLabel}
              </span>

              <div className="inline-flex flex-nowrap items-center justify-center gap-1.5 sm:gap-2">
                {localCopy.heroExamples.map((example) => (
                  <button
                    key={example.url}
                    type="button"
                    onClick={() => setRepoUrl(example.url)}
                    disabled={loading}
                    suppressHydrationWarning
                    aria-label={`${localCopy.heroExamplesLabel} ${example.label}`}
                    className={[
                      "landing-example inline-flex h-[30px] shrink-0 items-center justify-center whitespace-nowrap rounded-lg",
                      "border border-[var(--border-soft)] bg-[var(--example-chip-bg)] px-2 sm:px-3",
                      "font-brand text-[13px] font-medium leading-none text-[var(--text-muted)]",
                      "transition-[border-color,color,background-color] duration-150 ease-out",
                      "shadow-none hover:bg-[var(--example-chip-hover)] hover:text-[var(--text-heading)] active:bg-[var(--interactive-active)]",
                      "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--focus-ring)] focus-visible:ring-offset-2 focus-visible:ring-offset-[var(--bg-page)]",
                      "disabled:pointer-events-none disabled:opacity-50",
                    ].join(" ")}
                  >
                    {example.label}
                  </button>
                ))}
              </div>
            </div>
          </div>
        ) : null}
      </div>
    </section>
  );
}

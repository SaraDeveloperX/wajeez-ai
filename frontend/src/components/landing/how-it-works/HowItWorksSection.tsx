import type { LandingSectionProps } from "@/lib/landingCopy";
import OutlineIcon, { type OutlineIconName } from "@/components/shared/OutlineIcon";

const stepIcons: OutlineIconName[] = ["link", "layers", "messageSquare"];

function cn(...classes: Array<string | false | null | undefined>) {
  return classes.filter(Boolean).join(" ");
}

export default function HowItWorksSection({
  localCopy,
}: LandingSectionProps) {
  const steps = localCopy.steps ?? [];

  return (
    <section
      id="how-it-works"
      aria-labelledby="how-it-works-title"
      data-gsap-section="how"
      className={cn(
        "relative overflow-hidden bg-[var(--bg-page)] text-[var(--text-main)]",
        "landing-container py-16 sm:py-20 lg:py-[104px]",
      )}
    >
      <div className="mx-auto w-full max-w-[1200px]">
        <div
          data-gsap-group="how-heading"
          className="mx-auto flex max-w-[760px] flex-col items-center text-center"
        >
          <p
            className={cn(
              "mb-3.5 font-brand text-[10px] font-semibold uppercase leading-none",
              "tracking-[0.2em] text-[var(--text-muted)]",
              "sm:mb-4 sm:text-[10.5px] sm:tracking-[0.22em]",
            )}
          >
            {localCopy.howEyebrow}
          </p>

          <h2
            id="how-it-works-title"
            className={cn(
              "mx-auto max-w-[620px] font-brand font-bold text-[var(--text-heading)]",
              "[text-wrap:balance]",
              "text-[30px] leading-[1.08] tracking-[-0.04em]",
              "sm:text-[38px] sm:leading-[1.06]",
              "md:text-[42px] md:leading-[1.045]",
              "lg:text-[44px]",
            )}
          >
            {localCopy.howItWorksTitle}
          </h2>

          <p
            className={cn(
              "mt-4 max-w-[560px] font-brand",
              "text-[15px] leading-[1.65] text-[var(--text-muted)]",
              "sm:mt-5 sm:text-[16px] sm:leading-[1.65]",
              "lg:text-[16px]",
            )}
          >
            {localCopy.howItWorksIntro}
          </p>
        </div>

        <div className="mx-auto mt-9 w-full sm:mt-11 lg:mt-12">
          <ol className="grid auto-rows-fr gap-3 sm:gap-4 lg:grid-cols-3">
            {steps.map((step, index) => {
              const stepNumber = String(index + 1).padStart(2, "0");

              return (
                <li
                  key={step.title}
                  data-gsap-group="how-card"
                  className="min-w-0"
                >
                  <article
                    className={cn(
                      "group flex h-full min-h-[196px] flex-col rounded-[16px]",
                      "border border-[var(--border-soft)] bg-[var(--bg-card)]",
                      "p-6",
                      "shadow-[var(--shadow-hairline)]",
                      "transition-[border-color,background-color] duration-150 ease-out",
                      "hover:border-[var(--border-strong)] hover:bg-[var(--bg-soft)]",
                      "sm:min-h-[204px] sm:p-6",
                      "lg:min-h-[216px] lg:p-6",
                    )}
                  >
                    <div className="flex items-center justify-between gap-4">
                      <span className="landing-icon landing-icon-light">
                        <OutlineIcon name={stepIcons[index]} />
                      </span>
                      <span data-gsap-how-number className="font-brand text-[10px] font-medium uppercase tracking-[0.12em] text-[var(--text-muted)]">
                        {localCopy.stepLabel} {stepNumber}
                      </span>
                    </div>

                    <div className="flex flex-1 flex-col pt-6">
                      <h3
                        className={cn(
                          "max-w-[320px] font-brand font-semibold text-[var(--text-heading)]",
                          "text-[17px] leading-[1.24] tracking-[-0.018em]",
                          "sm:text-[18px]",
                          "lg:text-[18.5px]",
                        )}
                      >
                        {step.title}
                      </h3>

                      <p
                        className={cn(
                          "mt-2.5 max-w-[330px] font-brand",
                          "text-[13px] leading-[1.62] text-[var(--text-muted)]",
                          "sm:text-[13.5px] sm:leading-[1.65]",
                        )}
                      >
                        {step.desc}
                      </p>
                    </div>
                  </article>
                </li>
              );
            })}
          </ol>
        </div>
      </div>
    </section>
  );
}

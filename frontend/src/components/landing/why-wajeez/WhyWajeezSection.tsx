import type { LandingSectionProps } from "@/lib/landingCopy";
import OutlineIcon, {
  type OutlineIconName,
} from "@/components/shared/OutlineIcon";

const featureIcons: OutlineIconName[] = [
  "fileText",
  "messageSquare",
  "network",
  "route",
];

function cn(...classes: Array<string | false | null | undefined>) {
  return classes.filter(Boolean).join(" ");
}

export default function WhyWajeezSection({
  localCopy,
}: LandingSectionProps) {
  return (
    <section
      id="why-wajeez"
      aria-labelledby="why-wajeez-title"
      data-gsap-section="why"
      className="landing-container scroll-mt-20 bg-[var(--bg-page)] py-1 sm:py-3 lg:py-4"
    >
      <div
        className={cn(
          "relative -mx-3 overflow-hidden lg:-mx-5",
          "rounded-[22px] bg-[var(--footer-bg)]",

          // Mobile
          "px-3 py-5",

          // Tablet
          "sm:rounded-[26px] sm:py-5",

          // Desktop
          "lg:rounded-[28px] lg:px-5 lg:py-7",
        )}
      >
        <div className="relative z-10 lg:grid lg:grid-cols-[minmax(0,1fr)_minmax(0,1.1fr)] lg:items-center lg:gap-12 xl:gap-20">
          {/* Heading */}
          <div
            data-gsap-group="why-heading"
            className="mx-auto flex w-full flex-col items-center text-center lg:items-start lg:text-left"
          >
            <p
              className={cn(
                "font-brand font-semibold uppercase",
                "text-[var(--inverse-text-muted)]",

                // Mobile
                "text-[9.5px] leading-none tracking-[0.24em]",

                // Tablet
                "sm:text-[10.5px]",

                // Desktop
                "lg:text-[11px]",
              )}
            >
              {localCopy.whyEyebrow}
            </p>

            <h2
              id="why-wajeez-title"
              className={cn(
                "font-brand font-bold",
                "text-[var(--inverse-text)]",
                "tracking-[-0.04em]",

                // Mobile
                "mt-3 whitespace-nowrap",
                "text-[clamp(23px,6.4vw,27px)] leading-[1.08]",

                // Tablet
                "sm:mt-4 sm:max-w-[600px]",
                "sm:whitespace-normal sm:text-[40px]",

                // Desktop
                "lg:max-w-[760px]",
                "lg:text-[52px]",
              )}
            >
              {localCopy.whyTitle}
            </h2>

            <p
              className={cn(
                "font-brand text-[var(--inverse-text-muted)]",

                // Mobile
                "mt-3 w-full max-w-[315px]",
                "text-[12.5px] leading-[1.58]",

                // Tablet
                "sm:mt-4 sm:max-w-[590px]",
                "sm:text-[14.5px] sm:leading-[1.65]",

                // Desktop
                "lg:max-w-[680px]",
                "lg:text-[16px]",
              )}
            >
              {localCopy.whyIntro}
            </p>
          </div>

          {/* Features */}
          <div className="mt-3 sm:mt-4 lg:mt-0">
            <div
              className={cn(
                "grid",

                // Mobile
                "grid-cols-1 gap-2",

                // Tablet
                "sm:gap-2",

                // Desktop
                "lg:gap-2.5",
              )}
            >
              {localCopy.whyItems.map((item, index) => {
                const descriptionWords = item.desc.split(" ");

                return (
                <article
                  key={item.title}
                  data-gsap-group="why-card"
                  className={cn(
                    "relative min-w-0 overflow-hidden",
                    "border border-[var(--border-dark)]",
                    "bg-[var(--footer-bg)]",

                    // Mobile
                    "rounded-[15px]",
                    "px-3.5 py-2.5",

                    // Tablet
                    "sm:rounded-[17px]",
                    "sm:px-5 sm:py-3",

                    // Desktop
                    "lg:rounded-[18px]",
                    "lg:px-6 lg:py-4",

                    "transition-[translate,border-color,background-color] duration-150 ease-out",
                    "motion-safe:lg:hover:-translate-y-1",
                  )}
                >
                  <div className="relative z-10 flex h-full flex-col items-start text-left">
                    {/* Icon */}
                    <div
                      className={cn(
                        "flex shrink-0 items-center justify-center",
                        "bg-[var(--border-dark)]",
                        "text-[var(--inverse-text-muted)]",

                        // Mobile
                        "h-8 w-8 rounded-[10px]",

                        // Tablet
                        "sm:h-8 sm:w-8 sm:rounded-[11px]",

                        // Desktop
                        "lg:h-9 lg:w-9 lg:rounded-[13px]",
                      )}
                    >
                      <OutlineIcon
                        name={featureIcons[index] ?? "fileText"}
                      />
                    </div>

                    {/* Title */}
                    <h3
                      className={cn(
                        "font-brand font-semibold",
                        "text-[var(--inverse-text)]",
                        "tracking-[-0.02em]",

                        // Mobile
                        "mt-1 !min-h-0",
                        "text-[13.5px] leading-[1.22]",

                        // Tablet
                        "sm:text-[15px]",

                        // Desktop
                        "lg:mt-2 lg:text-[17px]",
                      )}
                    >
                      {item.title}
                    </h3>

                    {/* Description */}
                    <p
                      className={cn(
                        "font-brand",
                        "text-[var(--inverse-text-muted)]",

                        // Mobile
                        "mt-0.5 w-full",
                        "text-[11px] leading-[1.5]",

                        // Tablet
                        "sm:text-[12px]",
                        "sm:leading-[1.55]",

                        // Desktop
                        "lg:mt-1.5",
                        "lg:text-[13.5px]",
                        "lg:leading-[1.65]",
                      )}
                    >
                      {descriptionWords.slice(0, -2).join(" ")}{" "}
                      <span className="landing-card-ending">
                        {descriptionWords.slice(-2).join(" ")}
                      </span>
                    </p>
                  </div>
                </article>
                );
              })}
            </div>
          </div>
        </div>
      </div>
    </section>
  );
}

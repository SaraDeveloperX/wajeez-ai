import type { ReactNode } from "react";
import type { LandingCopy } from "@/lib/landingCopy";

interface FooterSectionProps {
  localCopy: LandingCopy;
}

function cn(...classes: Array<string | false | null | undefined>) {
  return classes.filter(Boolean).join(" ");
}

const LOGO_SRC = "/wajeez-logo.svg";

export default function FooterSection({ localCopy }: FooterSectionProps) {
  return (
    <footer
      id="footer"
      className="relative w-full overflow-hidden bg-[var(--footer-bg)] text-[var(--inverse-text)]"
    >
      <div
        className={cn(
          "landing-container relative z-10",
          "pt-12",
          "sm:pt-12",
          "lg:pt-16",
        )}
      >
        <div
          className="grid items-start gap-8 md:grid-cols-[minmax(0,1fr)_auto] md:gap-10"
        >
          <div className="flex min-w-0 max-w-[560px] flex-col items-start">
            <span
              aria-label={localCopy.footerTitle}
              role="img"
              className={cn(
                "block shrink-0 bg-[var(--inverse-text)]",
                "h-[28px] w-[104px] -ms-[7px]",
                "sm:h-[30px] sm:w-[112px] sm:-ms-2",
                "lg:h-[32px] lg:w-[120px] lg:-ms-[9px]",
              )}
              style={{
                WebkitMaskImage: `url(${LOGO_SRC})`,
                maskImage: `url(${LOGO_SRC})`,
                WebkitMaskRepeat: "no-repeat",
                maskRepeat: "no-repeat",
                WebkitMaskPosition: "left center",
                maskPosition: "left center",
                WebkitMaskSize: "contain",
                maskSize: "contain",
              }}
            />

            <p
              className={cn(
                "mt-3.5 max-w-[560px] font-brand [text-wrap:pretty]",
                "text-[14.5px] leading-[1.65] text-[var(--inverse-text-muted)]",
                "sm:mt-4 sm:text-[15.5px] sm:leading-[1.62]",
                "lg:text-[16px]",
              )}
            >
              {localCopy.footerDesc}
            </p>
          </div>

          <div
            className={cn(
              "flex min-w-0 flex-col gap-4",
              "md:items-end md:text-end",
            )}
          >
            <nav
              aria-label={localCopy.footerLinksLabel}
              className={cn(
                "flex flex-wrap items-center gap-x-5 gap-y-3",
                "md:justify-end",
              )}
            >
              <FooterLink href="#why-wajeez">
                {localCopy.footerWhyWajeez}
              </FooterLink>

              <FooterLink href="#how-it-works">
                {localCopy.footerHowItWorks}
              </FooterLink>
            </nav>

            <p className="font-brand text-[12px] font-medium leading-[1.45] text-[var(--inverse-text-muted)]">
              {localCopy.footerCopy}
            </p>
          </div>
        </div>

        {/* Bottom logo watermark area */}
        <div
          aria-hidden="true"
          data-gsap-footer-logo-trigger
          className={cn(
            "relative mt-8 flex h-[92px] justify-center overflow-visible",
            "sm:mt-10 sm:h-[120px]",
            "md:h-[138px]",
            "lg:mt-12 lg:h-[150px]",
          )}
        >
          <span
            data-gsap-footer-logo
            className={cn(
              "pointer-events-none absolute block shrink-0",
              "bg-[var(--decorative-footer-logo)]",
              "bottom-[-92px] h-[190px] w-[620px]",
              "sm:bottom-[-132px] sm:h-[280px] sm:w-[900px]",
              "md:bottom-[-158px] md:h-[340px] md:w-[1100px]",
              "lg:bottom-[-188px] lg:h-[410px] lg:w-[1360px]",
              "xl:bottom-[-210px] xl:h-[460px] xl:w-[1520px]",
            )}
            style={{
              WebkitMaskImage: "url(/wajeez-footer-logo.svg)",
              maskImage: "url(/wajeez-footer-logo.svg)",
              WebkitMaskRepeat: "no-repeat",
              maskRepeat: "no-repeat",
              WebkitMaskPosition: "center",
              maskPosition: "center",
              WebkitMaskSize: "contain",
              maskSize: "contain",
            }}
          />
        </div>
      </div>
    </footer>
  );
}

function FooterLink({
  href,
  children,
}: {
  href: string;
  children: ReactNode;
}) {
  return (
    <a
      href={href}
      className={cn(
        "inline-flex min-h-11 items-center font-brand",
        "text-[13px] font-medium leading-none text-[var(--inverse-text-muted)]",
        "transition-colors duration-150 hover:text-[var(--inverse-text)]",
        "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--inverse-text-muted)] focus-visible:ring-offset-2 focus-visible:ring-offset-[var(--footer-bg)]",
        "sm:text-[13.5px]",
      )}
    >
      {children}
    </a>
  );
}

"use client";

import { useLayoutEffect } from "react";
import type { RefObject } from "react";
import { gsap } from "gsap";
import { ScrollTrigger } from "gsap/ScrollTrigger";

const OAUTH_LANDING_MOTION_SKIP_KEY = "wajeez:skip-next-landing-motion";
let heroHasPlayed = false;

function consumeOAuthMotionSkip() {
  try {
    const skip = window.sessionStorage.getItem(
      OAUTH_LANDING_MOTION_SKIP_KEY,
    );

    if (skip) {
      window.sessionStorage.removeItem(
        OAUTH_LANDING_MOTION_SKIP_KEY,
      );
    }

    return Boolean(skip);
  } catch {
    return false;
  }
}

// Preserve React's text nodes and natural whitespace when splitting for motion.
function splitWords(
  element: HTMLElement,
  restore: Array<() => void>,
) {
  const walker = document.createTreeWalker(
    element,
    NodeFilter.SHOW_TEXT,
  );

  const nodes: Text[] = [];

  while (walker.nextNode()) {
    nodes.push(walker.currentNode as Text);
  }

  const words: HTMLSpanElement[] = [];

  nodes.forEach((node) => {
    if (!node.textContent?.trim()) return;

    const replacement = document.createDocumentFragment();

    const parts = node.textContent
      .split(/(\s+)/)
      .filter(Boolean)
      .map((part) => {
        if (/^\s+$/.test(part)) {
          return document.createTextNode(part);
        }

        const word = document.createElement("span");
        word.className = "landing-reveal-word";
        word.textContent = part;

        words.push(word);

        return word;
      });

    replacement.append(...parts);
    node.replaceWith(replacement);

    restore.push(() => {
      parts[0].replaceWith(node);
      parts.slice(1).forEach((part) => part.remove());
    });
  });

  return words;
}

const CLEAR_MOTION = "opacity,filter,transform";

function revealHeading(
  timeline: gsap.core.Timeline,
  words: HTMLElement[],
  compact: boolean,
) {
  timeline.fromTo(
    words,
    {
      opacity: 0,
      filter: compact ? "none" : "blur(5px)",
      y: compact ? 8 : 18,
    },
    {
      opacity: 1,
      filter: compact ? "none" : "blur(0px)",
      y: 0,
      duration: compact ? 0.45 : 0.75,
      stagger: compact ? 0.025 : 0.045,
      ease: "power3.out",
      clearProps: CLEAR_MOTION,
    },
    0,
  );
}

export function useLandingAnimations(
  rootRef: RefObject<HTMLElement | null>,
) {
  useLayoutEffect(() => {
    const root = rootRef.current;

    if (!root) return;

    const reducedMotion = window.matchMedia(
      "(prefers-reduced-motion: reduce)",
    );

    if (reducedMotion.matches) return;

    const compact = window.innerWidth < 768;
    const restore: Array<() => void> = [];

    // Create the context first so even a partially failed setup can be reverted.
    const context = gsap.context(() => {}, root);

    let cleaned = false;

    const cleanup = () => {
      if (cleaned) return;

      cleaned = true;

      context.revert();

      restore
        .reverse()
        .forEach((reset) => reset());
    };

    const softFade = {
      opacity: 1,
      y: 0,
      duration: 0.45,
      ease: "power2.out",
      clearProps: CLEAR_MOTION,
    };

    const fade = {
      opacity: 1,
      duration: 0.4,
      ease: "power2.out",
      clearProps: "opacity",
    };

    try {
      gsap.registerPlugin(ScrollTrigger);

      const skipHero =
        heroHasPlayed ||
        consumeOAuthMotionSkip();

      context.add(() => {
        /*
         * HERO
         */

        if (!skipHero) {
          const words = Array.from(
            root.querySelectorAll<HTMLElement>(
              "[data-gsap-hero-line]",
            ),
          )
            .filter(
              (line) =>
                line.getClientRects().length > 0,
            )
            .flatMap((line) =>
              splitWords(line, restore),
            );

          const hero = gsap.timeline({
            onComplete: () => {
              heroHasPlayed = true;
            },
          });

          revealHeading(hero, words, compact);

          hero.fromTo(
            root.querySelectorAll(
              '[data-gsap-hero="subtitle"]',
            ),
            {
              opacity: 0,
              y: 4,
            },
            softFade,
            0.65,
          );

          // Fade the form as one unit, including its action button.
          hero.fromTo(
            root.querySelectorAll(
              '[data-gsap-hero="input"]',
            ),
            {
              opacity: 0,
            },
            fade,
            compact ? 0.2 : 0.85,
          );

          hero.fromTo(
            root.querySelectorAll(
              'p[data-gsap-hero="support"]:not([role="status"])',
            ),
            {
              opacity: 0,
              y: 3,
            },
            softFade,
            0.98,
          );

          hero.fromTo(
            root.querySelectorAll(
              'div[data-gsap-hero="support"]',
            ),
            {
              opacity: 0,
            },
            fade,
            1.08,
          );
        }

        /*
         * SECTION HEADINGS
         */

        root
          .querySelectorAll<HTMLElement>(
            '[data-gsap-group$="-heading"]',
          )
          .forEach((group) => {
            const heading =
              group.querySelector<HTMLElement>("h2");

            if (!heading) return;

            const words = splitWords(
              heading,
              restore,
            );

            const timeline = gsap.timeline({
              scrollTrigger: {
                trigger: group,
                start: "top 88%",
                once: true,
              },
            });

            revealHeading(
              timeline,
              words,
              compact,
            );

            const paragraph =
              heading.nextElementSibling;

            if (paragraph) {
              timeline.fromTo(
                paragraph,
                {
                  opacity: 0,
                  y: 4,
                },
                softFade,
                0.55,
              );
            }
          });

        /*
         * CARDS
         */

        root
          .querySelectorAll<HTMLElement>(
            '[data-gsap-group$="-card"]',
          )
          .forEach((card) => {
            const siblings = Array.from(
              card.parentElement?.children ?? [],
            );

            const index =
              siblings.indexOf(card);

            const timeline = gsap.timeline({
              delay:
                window.innerWidth >= 768
                  ? index * 0.09
                  : 0,
              scrollTrigger: {
                trigger: card,
                start: "top 90%",
                once: true,
              },
            });

            timeline.fromTo(
              card,
              {
                opacity: 0,
                y: 10,
              },
              {
                ...softFade,
                duration: 0.6,
              },
              0,
            );

            const icon =
              card.querySelector(
                ".landing-icon",
              );

            if (icon) {
              timeline.fromTo(
                icon,
                {
                  opacity: 0,
                  scale: 0.96,
                },
                {
                  opacity: 1,
                  scale: 1,
                  duration: 0.3,
                  ease: "power2.out",
                  clearProps:
                    CLEAR_MOTION,
                },
                0.2,
              );
            }
          });

        /*
         * FOOTER
         */

        const footer =
          root.querySelector("#footer");

        if (footer) {
          const timeline = gsap.timeline({
            scrollTrigger: {
              trigger: footer,
              start: "top 88%",
              once: true,
            },
          });

          const footerLogo =
            footer.querySelector<HTMLElement>(
              "[data-gsap-footer-logo]",
            );

          /*
           * Large Wajeez wordmark:
           * A short opacity/transform reveal avoids repainting the large mask.
           */
          if (footerLogo) {
            timeline.fromTo(
              footerLogo,
              {
                opacity: 0,
                y: compact ? 8 : 12,
              },
              {
                opacity: 1,
                y: 0,
                duration: 0.45,
                ease: "power3.out",
                clearProps:
                  "opacity,transform",
              },
              0,
            );
          }

          /*
           * Remaining footer copy appears after the wordmark.
           * Excludes the large logo so it never receives two animations.
           */
          timeline.fromTo(
            footer.querySelectorAll(
              "p:not([data-gsap-footer-logo])",
            ),
            {
              opacity: 0,
              y: 3,
            },
            softFade,
            footerLogo ? 0.25 : 0,
          );

          timeline.fromTo(
            footer.querySelectorAll("nav"),
            {
              opacity: 0,
            },
            fade,
            footerLogo ? 0.38 : 0.12,
          );
        }
      });

      ScrollTrigger.refresh();
    } catch {
      // Motion must never prevent the landing page from remaining readable.
      cleanup();
    }

    const handleReducedMotion = (
      event: MediaQueryListEvent,
    ) => {
      if (event.matches) {
        cleanup();
      }
    };

    reducedMotion.addEventListener(
      "change",
      handleReducedMotion,
    );

    return () => {
      reducedMotion.removeEventListener(
        "change",
        handleReducedMotion,
      );

      cleanup();
    };
  }, [rootRef]);
}

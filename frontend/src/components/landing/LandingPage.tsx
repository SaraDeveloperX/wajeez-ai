"use client";

import { useRef } from "react";
import HeroSection from "./HeroSection";
import WhyWajeezSection from "./why-wajeez/WhyWajeezSection";
import HowItWorksSection from "./how-it-works/HowItWorksSection";
import FooterSection from "./footer/FooterSection";
import { useLandingAnimations } from "./LandingAnimations";
import { APP_COPY } from "@/lib/copy";
import { LANDING_COPY } from "@/lib/landingCopy";

interface LandingPageProps {
  repoUrl: string;
  setRepoUrl: (url: string) => void;
  loading: boolean;
  error: string | null;
  navNoticeKey: string | null;
  onAnalyze: () => void;
  onClear: () => void;
}

export default function LandingPage({
  repoUrl,
  setRepoUrl,
  loading,
  error,
  navNoticeKey,
  onAnalyze,
  onClear,
}: LandingPageProps) {
  const localCopy = LANDING_COPY;
  const landingRef = useRef<HTMLElement | null>(null);
  useLandingAnimations(landingRef);

  const navNotice: string | null =
    navNoticeKey &&
    typeof (APP_COPY.app as unknown as Record<string, unknown>)?.[navNoticeKey] ===
      "string"
      ? ((APP_COPY.app as unknown as Record<string, string>)[navNoticeKey] as string)
      : navNoticeKey;

  return (
    <main
      ref={landingRef}
      className="font-ui w-full bg-[var(--bg-page)] text-[var(--text-main)]"
    >

      <HeroSection
        localCopy={localCopy}
        navNoticeKey={navNoticeKey}
        navNotice={navNotice}
        repoUrl={repoUrl}
        setRepoUrl={setRepoUrl}
        loading={loading}
        error={error}
        onAnalyze={onAnalyze}
        onClear={onClear}
      />

      <WhyWajeezSection localCopy={localCopy} />

      <HowItWorksSection localCopy={localCopy} />

      <FooterSection localCopy={localCopy} />
    </main>
  );
}

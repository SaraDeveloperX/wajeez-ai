"use client";

import Image from "next/image";
import { useRouter } from "next/navigation";
import { useEffect } from "react";
import { APP_COPY } from "@/lib/copy";
import {
  AUTH_CALLBACK_PATH,
  clearAuthCallbackPending,
  createOAuthCallbackExchange,
  finishOAuthCallback,
  readOAuthCallback,
} from "@/lib/oauthCallback";

const completeOAuthCallback = createOAuthCallbackExchange(async () => {
  const { supabase } = await import("@/lib/supabase");
  return supabase;
});

const removeCallbackQuery = () => {
  window.history.replaceState(
    window.history.state,
    document.title,
    AUTH_CALLBACK_PATH,
  );
};

export default function AuthCallbackPage() {
  const router = useRouter();

  useEffect(() => {
    let active = true;
    const callback = readOAuthCallback(new URL(window.location.href));

    void finishOAuthCallback({
      ...callback,
      completeExchange: completeOAuthCallback,
      cleanUrl: () => {
        if (active) removeCallbackQuery();
      },
      navigate: (destination) => {
        if (!active) return;
        clearAuthCallbackPending();
        router.replace(destination);
      },
    });

    return () => {
      active = false;
    };
  }, [router]);

  return (
    <main className="flex min-h-screen items-center justify-center bg-[var(--bg-page)] px-6">
      <section
        aria-live="polite"
        className="flex w-full max-w-sm flex-col items-center rounded-[20px] border border-[var(--border-soft)] bg-[var(--bg-card)] px-8 py-10 text-center shadow-[var(--shadow-card)]"
      >
        <Image
          src="/wajeez-logo.svg"
          alt={APP_COPY.nav.brand}
          width={124}
          height={34}
          priority
          className="h-[31px] w-auto object-contain"
        />

        <span
          aria-hidden="true"
          className="mt-8 h-5 w-5 animate-spin rounded-full border-2 border-[var(--border-soft)] border-t-[var(--text-heading)]"
        />

        <h1 className="mt-5 font-brand text-[18px] font-bold tracking-[-0.025em] text-[var(--text-heading)]">
          {APP_COPY.nav.completingSignIn}
        </h1>
        <p className="mt-2 font-brand text-[12.5px] leading-5 text-[var(--text-muted)]">
          {APP_COPY.nav.returningToWajeez}
        </p>
      </section>
    </main>
  );
}

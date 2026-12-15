"use client";

import Image from "next/image";
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { gsap } from "gsap";
import type { User } from "@supabase/supabase-js";

import { APP_COPY } from "@/lib/copy";
import "./auth.css";

interface AuthBarProps {
  user: User | null;
  activeItem: "create" | "saved" | null;
  onLogin: () => void;
  authLoading?: boolean;
  authRedirecting?: boolean;
  onLogout: () => void;
  onCreateBrief: () => void;
  onSavedBriefs: () => void;
}

const LOGO_SRC = "/wajeez-logo.svg";

type LandingHref = "#why-wajeez" | "#how-it-works";

const LANDING_HREFS: LandingHref[] = ["#why-wajeez", "#how-it-works"];

const extensionHydrationProps = { suppressHydrationWarning: true };
const GITHUB_AVATAR_HOST = "avatars.githubusercontent.com";

type IdentityMetadata = Record<string, unknown>;

function cn(...classes: Array<string | false | null | undefined>) {
  return classes.filter(Boolean).join(" ");
}

function formatUsername(value: string) {
  return value
    .replace(/[_-]+/g, " ")
    .replace(/\s+/g, " ")
    .trim()
    .split(" ")
    .map((part) =>
      part
        ? part.charAt(0).toUpperCase() + part.slice(1).toLowerCase()
        : "",
    )
    .join(" ");
}

function asIdentityMetadata(value: unknown): IdentityMetadata | null {
  if (!value || typeof value !== "object" || Array.isArray(value)) {
    return null;
  }

  return value as IdentityMetadata;
}

function firstMetadataValue(
  sources: IdentityMetadata[],
  keys: string[],
): string | null {
  for (const source of sources) {
    for (const key of keys) {
      const value = source[key];

      if (typeof value === "string" && value.trim()) {
        return value.trim();
      }
    }
  }

  return null;
}

function emailPrefix(email: string | null): string | null {
  const prefix = email?.split("@", 1)[0]?.trim();

  return prefix ? formatUsername(prefix) : null;
}

function safeGitHubAvatarUrl(value: string | null): string | null {
  if (!value) return null;

  try {
    const url = new URL(value);

    if (
      url.protocol !== "https:" ||
      url.hostname !== GITHUB_AVATAR_HOST
    ) {
      return null;
    }

    return url.toString();
  } catch {
    return null;
  }
}

function AccountInitial({
  initial,
  className,
}: {
  initial: string;
  className?: string;
}) {
  return (
    <span
      className={cn(
        "flex shrink-0 items-center justify-center rounded-full",
        "bg-[var(--bg-muted)]",
        "font-brand font-semibold leading-none text-[var(--navy)]",
        className,
      )}
    >
      {initial}
    </span>
  );
}

function ChevronIcon({ open }: { open?: boolean }) {
  return (
    <svg
      viewBox="0 0 16 16"
      aria-hidden="true"
      className={cn(
        "h-3 w-3 shrink-0",
        "text-[var(--text-muted)]",
        "transition-transform duration-200 ease-out",
        open && "rotate-180",
      )}
    >
      <path
        d="M4.25 6.25L8 10l3.75-3.75"
        fill="none"
        stroke="currentColor"
        strokeWidth="1.5"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
    </svg>
  );
}

export default function AuthBar({
  user,
  activeItem,
  onLogin,
  authLoading = false,
  authRedirecting = false,
  onLogout,
  onCreateBrief,
  onSavedBriefs,
}: AuthBarProps) {
  const COPY = APP_COPY.nav;

  const LANDING_LINKS: Array<readonly [LandingHref, string]> = [
    ["#why-wajeez", COPY.whyWajeez],
    ["#how-it-works", COPY.howItWorks],
  ];

  const [failedAvatarUrl, setFailedAvatarUrl] =
    useState<string | null>(null);

  const [accountOpen, setAccountOpen] = useState(false);
  const [accountRendered, setAccountRendered] = useState(false);

  const [signInOpen, setSignInOpen] = useState(false);
  const [signInRendered, setSignInRendered] = useState(false);

  const [activeLandingHref, setActiveLandingHref] =
    useState<LandingHref | null>(null);

  const navbarRef = useRef<HTMLElement | null>(null);

  const accountRef = useRef<HTMLDivElement | null>(null);
  const accountPanelRef = useRef<HTMLDivElement | null>(null);

  const signInRef = useRef<HTMLDivElement | null>(null);
  const signInPanelRef = useRef<HTMLElement | null>(null);

  const isCreateActive = activeItem === "create";
  const isSavedActive = activeItem === "saved";
  const isLanding = isCreateActive;

  const identityMetadata = [
    asIdentityMetadata(user?.user_metadata),

    ...(user?.identities ?? []).map((identity) =>
      asIdentityMetadata(identity.identity_data),
    ),
  ].filter(
    (source): source is IdentityMetadata => source !== null,
  );

  const accountEmail =
    (typeof user?.email === "string" && user.email.trim()
      ? user.email.trim()
      : null) ||
    firstMetadataValue(identityMetadata, ["email"]);

  const username =
    firstMetadataValue(identityMetadata, [
      "full_name",
      "name",
      "user_name",
      "preferred_username",
      "login",
    ]) ||
    emailPrefix(accountEmail) ||
    COPY.account;

  const accountHandle = firstMetadataValue(identityMetadata, ["user_name", "preferred_username", "login"]);
  const accountDetail = accountHandle ? `@${accountHandle.replace(/^@/, "")}` : accountEmail;

  const avatarUrl = safeGitHubAvatarUrl(
    firstMetadataValue(identityMetadata, [
      "avatar_url",
      "picture",
      "avatar",
    ]),
  );

  const safeAvatarUrl =
    avatarUrl && failedAvatarUrl !== avatarUrl
      ? avatarUrl
      : null;

  const initial =
    username.charAt(0).toUpperCase() ||
    COPY.brand.charAt(0);

  useEffect(() => {
    function handlePointerDown(event: PointerEvent) {
      if (
        accountRef.current &&
        !accountRef.current.contains(event.target as Node)
      ) {
        setAccountOpen(false);
      }

      if (
        signInRef.current &&
        !signInRef.current.contains(event.target as Node)
      ) {
        setSignInOpen(false);
      }
    }

    function handleKeyDown(event: KeyboardEvent) {
      if (event.key === "Escape") {
        for (const container of [accountRef.current, signInRef.current]) {
          const trigger = container?.querySelector<HTMLButtonElement>("button[aria-haspopup]");
          if (trigger?.getAttribute("aria-expanded") === "true" && container?.contains(document.activeElement)) {
            trigger.focus();
          }
        }
        setAccountOpen(false);
        setSignInOpen(false);
      }
    }

    document.addEventListener(
      "pointerdown",
      handlePointerDown,
    );

    document.addEventListener(
      "keydown",
      handleKeyDown,
    );

    return () => {
      document.removeEventListener(
        "pointerdown",
        handlePointerDown,
      );

      document.removeEventListener(
        "keydown",
        handleKeyDown,
      );
    };
  }, []);

  useEffect(() => {
    if (!isLanding) {
      const frame = window.requestAnimationFrame(() => {
        setActiveLandingHref(null);
      });

      return () => {
        window.cancelAnimationFrame(frame);
      };
    }

    let frame: number | null = null;

    function getCurrentSection() {
      const activationY = window.innerHeight * 0.42;

      for (const href of LANDING_HREFS) {
        const section = document.getElementById(
          href.slice(1),
        );

        if (!section) continue;

        const rect = section.getBoundingClientRect();

        const isInActiveZone =
          rect.top <= activationY &&
          rect.bottom >= activationY;

        if (isInActiveZone) {
          return href;
        }
      }

      return null;
    }

    function updateActiveSection() {
      frame = null;
      setActiveLandingHref(getCurrentSection());
    }

    function requestUpdate() {
      if (frame !== null) return;

      frame = window.requestAnimationFrame(
        updateActiveSection,
      );
    }

    function handleHashChange() {
      requestUpdate();
    }

    requestUpdate();

    window.addEventListener("scroll", requestUpdate, {
      passive: true,
    });

    window.addEventListener(
      "resize",
      requestUpdate,
    );

    window.addEventListener(
      "hashchange",
      handleHashChange,
    );

    return () => {
      if (frame !== null) {
        window.cancelAnimationFrame(frame);
      }

      window.removeEventListener(
        "scroll",
        requestUpdate,
      );

      window.removeEventListener(
        "resize",
        requestUpdate,
      );

      window.removeEventListener(
        "hashchange",
        handleHashChange,
      );
    };
  }, [isLanding]);

  useLayoutEffect(() => {
    const root = navbarRef.current;

    if (!root) return;

    const entries = [
      {
        element: accountPanelRef.current,
        open: accountOpen,
        rendered: accountRendered,
        onClosed: () =>
          setAccountRendered(false),
      },
      {
        element: signInPanelRef.current,
        open: signInOpen,
        rendered: signInRendered,
        onClosed: () =>
          setSignInRendered(false),
      },
    ];

    if (
      window
        .matchMedia(
          "(prefers-reduced-motion: reduce)",
        )
        .matches
    ) {
      entries.forEach(
        ({ open, rendered, onClosed }) => {
          if (rendered && !open) {
            onClosed();
          }
        },
      );

      return;
    }

    const context = gsap.context(() => {
      entries.forEach(
        ({
          element,
          open,
          rendered,
          onClosed,
        }) => {
          if (!element || !rendered) return;

          gsap.killTweensOf(element);

          if (open) {
            gsap.fromTo(
              element,
              {
                autoAlpha: 0,
                scale: 0.98,
                y: -8,
              },
              {
                autoAlpha: 1,
                duration: 0.2,
                ease: "power3.out",
                scale: 1,
                y: 0,
              },
            );
          } else {
            gsap.to(element, {
              autoAlpha: 0,
              duration: 0.15,
              ease: "power3.in",
              pointerEvents: "none",
              scale: 0.98,
              y: -6,
              onComplete: onClosed,
            });
          }
        },
      );
    }, root);

    return () => {
      context.revert();
    };
  }, [
    accountOpen,
    accountRendered,
    signInOpen,
    signInRendered,
  ]);

  const toggleAccount = () => {
    if (accountOpen) {
      setAccountOpen(false);
      return;
    }

    setAccountRendered(true);
    setAccountOpen(true);
  };

  const toggleSignIn = () => {
    if (authRedirecting) return;

    if (signInOpen) {
      setSignInOpen(false);
      return;
    }

    setSignInRendered(true);
    setSignInOpen(true);
  };

  const focusRing = cn(
    "focus-visible:outline-none",
    "focus-visible:ring-2",
    "focus-visible:ring-[var(--focus-ring)]",
    "focus-visible:ring-offset-2",
    "focus-visible:ring-offset-[var(--bg-page)]",
  );

  const navTextClass =
    "font-brand !text-[13px] font-medium !leading-none tracking-[-0.006em]";

  const navItemClass = cn(
    "wajeez-navbar-control inline-flex shrink-0 cursor-pointer items-center justify-center",
    "rounded-full px-3",
    navTextClass,
    "text-[var(--text-muted)]",
    "transition-[background-color,color] duration-150",
    "hover:bg-[var(--status-neutral-bg)]",
    "hover:text-[var(--text-heading)]",
    "active:bg-[var(--interactive-active)]",
    focusRing,
  );

  const activeNavItemClass = cn(
    navItemClass,
    "bg-[var(--status-neutral-bg)]",
    "text-[var(--text-heading)]",
  );

  function getLandingNavItemClass(
    isActive: boolean,
  ) {
    return cn(
      navItemClass,
      isActive &&
        "bg-[var(--status-neutral-bg)] text-[var(--text-heading)]",
    );
  }

  const signInButtonClass = cn(
    "wajeez-navbar-control wajeez-sign-in inline-flex shrink-0",
    "cursor-pointer items-center justify-center",
    navTextClass,
    "transition-[background-color,border-color] duration-150",
    focusRing,
  );

  /*
   * Logged-in account button
   *
   * Mobile:
   * avatar only
   *
   * Desktop:
   * avatar + username + chevron
   */
  const accountButtonClass = cn(
    "wajeez-navbar-control wajeez-account-trigger group inline-flex cursor-pointer items-center",
    "transition-[background-color,box-shadow] duration-150",

    // Mobile
    "w-[var(--navbar-control-size)] justify-center rounded-full",
    "bg-transparent",

    // Desktop
    "lg:w-auto",
    "lg:justify-start lg:gap-2",
    "lg:rounded-full",
    "lg:bg-[var(--bg-soft)]",
    "lg:py-1 lg:pl-1.5 lg:pr-3",

    "lg:hover:bg-[var(--interactive-hover)]",
    "lg:hover:shadow-[0_4px_12px_color-mix(in_srgb,var(--shadow-color)_5%,transparent)]",

    focusRing,
  );

  const accountAvatarClass = cn(
    "shrink-0 rounded-full object-cover",

    // Mobile
    "h-8 w-8",

    // Desktop
    "lg:h-8 lg:w-8",
  );

  const accountNameClass = cn(
    "hidden lg:block",
    "max-w-[130px] truncate",
    "font-brand",
    "text-[13px] font-semibold leading-none",
    "tracking-[-0.01em]",
    "text-[var(--navy)]",
  );

  const dropdownNameClass =
    "font-brand text-[13px] font-semibold leading-[1.15] tracking-[-0.01em]";

  const dropdownMetaClass =
    "font-brand text-[11px] font-medium leading-[1.3] text-[var(--text-muted)]";

  const dropdownItemTextClass =
    "font-brand text-[12.5px] font-medium leading-none";

  const menuItemClass = cn(
    "flex h-10 w-full cursor-pointer",
    "items-center justify-between",
    "rounded-[10px] px-3",
    dropdownItemTextClass,
    "text-[var(--text-main)]",
    "transition-[background-color,color] duration-150",
    "hover:bg-[var(--interactive-hover)]",
    "hover:text-[var(--navy)]",
    "focus-visible:outline-none",
    "focus-visible:ring-2",
    "focus-visible:ring-[var(--focus-ring)]",
  );

  const logoutItemClass = cn(
    menuItemClass,
    "hover:bg-[var(--danger-bg)]",
    "hover:text-[var(--danger-text)]",
  );

  const closeAccountMenu = () => {
    setAccountOpen(false);
  };

  const handleLogoClick = () => {
    setActiveLandingHref(null);
    onCreateBrief();
  };

  const handleCreateClick = () => {
    closeAccountMenu();
    onCreateBrief();
  };

  const handleSavedClick = () => {
    closeAccountMenu();
    onSavedBriefs();
  };

  const handleLogoutClick = () => {
    closeAccountMenu();
    onLogout();
  };

  const handleLoginClick = () => {
    if (authRedirecting) return;

    setSignInOpen(false);
    onLogin();
  };

  return (
    <header
      ref={navbarRef}
      className={cn(
        "wajeez-navbar sticky top-0 z-[100] w-full",
        "border-b border-[var(--border-soft)]",
        "bg-[var(--navbar-bg)]/96",
      )}
    >
      <nav
        className={cn(
          "wajeez-navbar-inner relative mx-auto flex",
          "items-center justify-between",
          "gap-2 sm:gap-4",
        )}
      >
        {/* Left */}
        <div className="flex min-w-0 items-center gap-4 lg:gap-8">
          <button
            {...extensionHydrationProps}
            type="button"
            onClick={handleLogoClick}
            className={cn(
              "wajeez-navbar-control flex shrink-0 cursor-pointer",
              "items-center rounded-full",
              "transition-opacity duration-150",
              "hover:opacity-80",
              focusRing,
            )}
            aria-label={COPY.brand}
          >
            <Image
              src={LOGO_SRC}
              alt={COPY.brand}
              width={1449}
              height={601}
              priority={!isLanding}
              loading={isLanding ? "eager" : undefined}
              className="wajeez-navbar-logo"
              style={{ width: "auto" }}
              draggable={false}
            />
          </button>

          <div
            aria-label={COPY.primaryNavigation}
            className="hidden items-center gap-1.5 lg:flex"
          >
            {isLanding ? (
              LANDING_LINKS.map(
                ([href, label]) => (
                  <a
                    key={href}
                    href={href}
                    aria-current={
                      activeLandingHref === href
                        ? "page"
                        : undefined
                    }
                    className={getLandingNavItemClass(
                      activeLandingHref === href,
                    )}
                  >
                    {label}
                  </a>
                ),
              )
            ) : (
              <>
                <button
                  {...extensionHydrationProps}
                  type="button"
                  onClick={onCreateBrief}
                  aria-current={
                    isCreateActive
                      ? "page"
                      : undefined
                  }
                  className={
                    isCreateActive
                      ? activeNavItemClass
                      : navItemClass
                  }
                >
                  {COPY.create}
                </button>

                <button
                  {...extensionHydrationProps}
                  type="button"
                  onClick={onSavedBriefs}
                  aria-current={
                    isSavedActive
                      ? "page"
                      : undefined
                  }
                  className={
                    isSavedActive
                      ? activeNavItemClass
                      : navItemClass
                  }
                >
                  {COPY.saved}
                </button>
              </>
            )}
          </div>
        </div>

        {/* Right */}
        <div className="wajeez-auth-slot flex shrink-0 items-center justify-end gap-1 sm:gap-1.5">
          {user ? (
            <div
              ref={accountRef}
              className="relative"
            >
              {/* Account trigger */}
              <button
                {...extensionHydrationProps}
                type="button"
                onClick={toggleAccount}
                className={accountButtonClass}
                aria-label={COPY.account}
                aria-haspopup="menu"
                aria-expanded={accountOpen}
              >
                {safeAvatarUrl ? (
                  <Image
                    src={safeAvatarUrl}
                    alt={username}
                    width={34}
                    height={34}
                    className={accountAvatarClass}
                    onError={() =>
                      setFailedAvatarUrl(
                        safeAvatarUrl,
                      )
                    }
                  />
                ) : (
                  <AccountInitial
                    initial={initial}
                    className="h-8 w-8 text-[12px] lg:text-[11px]"
                  />
                )}

                <span className={accountNameClass}>
                  {username}
                </span>

                <span className="hidden lg:block">
                  <ChevronIcon
                    open={accountOpen}
                  />
                </span>
              </button>

              {/* Account dropdown */}
              {accountRendered ? (
                <div
                  ref={accountPanelRef}
                  aria-hidden={!accountOpen}
                  inert={!accountOpen}
                  role="menu"
                  className={cn(
                    "wajeez-account-menu",
                    "absolute end-0",
                    "top-[calc(100%+10px)]",
                    "z-50",

                    "w-[228px]",
                    "max-w-[calc(100vw-1rem)]",

                    "overflow-hidden",
                    "rounded-[16px]",

                    "border border-[var(--border-soft)]",
                    "bg-[var(--surface-1)]",

                    "p-1.5",

                    "shadow-[0_18px_50px_color-mix(in_srgb,var(--shadow-color)_10%,transparent)]",
                  )}
                >
                  {/* Identity */}
                  <div
                    className={cn(
                      "flex items-center gap-2.5",
                      "rounded-[12px]",
                      "px-2 py-2.5",
                    )}
                  >
                    {safeAvatarUrl ? (
                      <Image
                        src={safeAvatarUrl}
                        alt={username}
                        width={36}
                        height={36}
                        className={cn(
                          "h-9 w-9 shrink-0",
                          "rounded-full object-cover",
                        )}
                        onError={() =>
                          setFailedAvatarUrl(
                            safeAvatarUrl,
                          )
                        }
                      />
                    ) : (
                      <AccountInitial
                        initial={initial}
                        className="h-9 w-9 text-[12px]"
                      />
                    )}

                    <div className="min-w-0">
                      <p
                        className={cn(
                          "truncate text-[var(--navy)]",
                          dropdownNameClass,
                        )}
                      >
                        {username}
                      </p>

                      {accountDetail ? (
                        <p
                          className={cn(
                            "mt-1 truncate",
                            dropdownMetaClass,
                          )}
                        >
                          {accountDetail}
                        </p>
                      ) : null}
                    </div>
                  </div>

                  <div className="mx-2 my-1 h-px bg-[var(--border-soft)]" />

                  {/* Navigation */}
                  <div className="grid gap-0.5">
                    {!isLanding ? (
                      <button
                        {...extensionHydrationProps}
                        type="button"
                        role="menuitem"
                        onClick={handleCreateClick}
                        className={menuItemClass}
                      >
                        <span>
                          {COPY.create}
                        </span>

                        <svg
                          viewBox="0 0 16 16"
                          aria-hidden="true"
                          className="h-3.5 w-3.5 text-[var(--text-muted)]"
                        >
                          <path
                            d="M8 3v10M3 8h10"
                            fill="none"
                            stroke="currentColor"
                            strokeWidth="1.45"
                            strokeLinecap="round"
                          />
                        </svg>
                      </button>
                    ) : null}

                    <button
                      {...extensionHydrationProps}
                      type="button"
                      role="menuitem"
                      onClick={handleSavedClick}
                      className={menuItemClass}
                    >
                      <span>{COPY.saved}</span>

                      <svg
                        viewBox="0 0 16 16"
                        aria-hidden="true"
                        className="h-3.5 w-3.5 text-[var(--text-muted)]"
                      >
                        <path
                          d="M4 2.75h8v10.5L8 10.5l-4 2.75V2.75Z"
                          fill="none"
                          stroke="currentColor"
                          strokeWidth="1.35"
                          strokeLinejoin="round"
                        />
                      </svg>
                    </button>
                  </div>

                  <div className="mx-2 my-1 h-px bg-[var(--border-soft)]" />

                  {/* Logout */}
                  <button
                    {...extensionHydrationProps}
                    type="button"
                    role="menuitem"
                    onClick={handleLogoutClick}
                    className={logoutItemClass}
                  >
                    <span>{COPY.signOut}</span>

                    <svg
                      viewBox="0 0 16 16"
                      aria-hidden="true"
                      className="h-3.5 w-3.5 text-current"
                    >
                      <path
                        d="M6.25 3.25H3.75a1.5 1.5 0 0 0-1.5 1.5v6.5a1.5 1.5 0 0 0 1.5 1.5h2.5M9.25 5.25 12 8l-2.75 2.75M4.75 8H12"
                        fill="none"
                        stroke="currentColor"
                        strokeWidth="1.45"
                        strokeLinecap="round"
                        strokeLinejoin="round"
                      />
                    </svg>
                  </button>
                </div>
              ) : null}
            </div>
          ) : authLoading ? (
            <span
              role="status"
              aria-label="Loading account"
              className="wajeez-navbar-control wajeez-auth-placeholder inline-flex items-center justify-center"
            >
              <span aria-hidden="true" className="h-8 w-8 rounded-full bg-[var(--bg-muted)]" />
            </span>
          ) : (
            <div
              ref={signInRef}
              className="relative"
            >
              {/* Sign in button */}
              <button
                {...extensionHydrationProps}
                type="button"
                onClick={toggleSignIn}
                disabled={authRedirecting}
                aria-busy={authRedirecting}
                className={cn(signInButtonClass, authRedirecting && "wajeez-auth-progress")}
                aria-haspopup="dialog"
                aria-expanded={signInOpen}
              >
                {authRedirecting ? <span className="wajeez-auth-spinner" aria-hidden="true" /> : null}
                {authRedirecting
                  ? COPY.signingIn
                  : COPY.signIn}
              </button>

              {/* Sign in dialog */}
              {signInRendered ? (
                <section
                  ref={signInPanelRef}
                  aria-hidden={!signInOpen}
                  inert={!signInOpen}
                  role="dialog"
                  aria-modal="false"
                  aria-labelledby="wajeez-sign-in-title"
                  aria-describedby="wajeez-sign-in-description"
                  className={cn(
                    "absolute end-0",
                    "top-[calc(100%+12px)]",
                    "z-50",

                    "wajeez-sign-in-panel",

                    "rounded-[18px]",

                    "border border-[var(--border-soft)]",
                    "bg-[var(--bg-card)]",

                    "p-5",

                    "shadow-[0_24px_64px_color-mix(in_srgb,var(--shadow-color)_14%,transparent)]",
                  )}
                >
                  <div className="flex items-start justify-between gap-4">
                    <h2
                      id="wajeez-sign-in-title"
                      className="pt-2 font-brand text-[20px] font-bold leading-tight tracking-[-0.025em] text-[var(--text-heading)]"
                    >
                      {COPY.signInTitle}
                    </h2>

                    <button
                      type="button"
                      onClick={() =>
                        setSignInOpen(false)
                      }
                      aria-label={COPY.closeSignIn}
                      className={cn(
                        "flex h-10 w-10 shrink-0",
                        "items-center justify-center",
                        "rounded-full",

                        "border border-[var(--border-soft)]",
                        "bg-[var(--bg-card)]",

                        "text-[var(--text-muted)]",

                        "transition-[border-color,background-color,color] duration-150",

                        "hover:border-[var(--border-strong)]",
                        "hover:bg-[var(--status-neutral-bg)]",
                        "hover:text-[var(--text-heading)]",

                        focusRing,
                      )}
                    >
                      <svg
                        viewBox="0 0 16 16"
                        aria-hidden="true"
                        className="h-3.5 w-3.5"
                      >
                        <path
                          d="m4.5 4.5 7 7m0-7-7 7"
                          fill="none"
                          stroke="currentColor"
                          strokeWidth="1.5"
                          strokeLinecap="round"
                        />
                      </svg>
                    </button>
                  </div>

                  <div>
                    <p
                      id="wajeez-sign-in-description"
                      className={cn(
                        "mt-2.5",
                        "font-brand",
                        "text-[13.5px]",
                        "leading-[1.65]",
                        "text-[var(--text-muted)]",
                      )}
                    >
                      {COPY.signInSubtitle}
                    </p>
                  </div>

                  <button
                    type="button"
                    onClick={handleLoginClick}
                    disabled={authRedirecting}
                    aria-busy={authRedirecting}
                    className={cn(
                      "wajeez-auth-action",
                      "mt-5",
                      "flex h-12 w-full",
                      "items-center justify-center",
                      "gap-2.5",

                      "rounded-[14px]",

                      "border border-[var(--button-bg)]",
                      "bg-[var(--button-bg)]",

                      "px-4",

                      "font-brand",
                      "text-[13.5px] font-semibold",
                      "text-[var(--button-text)]",

                      "shadow-[0_8px_22px_color-mix(in_srgb,var(--shadow-color)_12%,transparent)]",

                      "transition-[background-color,box-shadow,transform] duration-150",

                      "hover:-translate-y-px",
                      "hover:bg-[var(--button-bg-hover)]",
                      "hover:shadow-[0_12px_28px_color-mix(in_srgb,var(--shadow-color)_16%,transparent)]",

                      "disabled:cursor-wait",
                      "disabled:opacity-75",
                      "disabled:hover:translate-y-0",

                      focusRing,
                    )}
                  >
                    <svg
                      viewBox="0 0 24 24"
                      aria-hidden="true"
                      className="h-[18px] w-[18px] shrink-0 fill-current"
                    >
                      <path d="M12 .8a11.4 11.4 0 0 0-3.6 22.2c.6.1.8-.3.8-.6v-2.2c-3.3.7-4-1.4-4-1.4-.5-1.4-1.3-1.7-1.3-1.7-1.1-.7.1-.7.1-.7 1.2.1 1.8 1.2 1.8 1.2 1.1 1.8 2.8 1.3 3.5 1 .1-.8.4-1.3.8-1.6-2.6-.3-5.4-1.3-5.4-5.7 0-1.3.5-2.3 1.2-3.1-.1-.3-.5-1.5.1-3.1 0 0 1-.3 3.2 1.2a11 11 0 0 1 5.8 0C17.2 5 18.2 5.3 18.2 5.3c.6 1.6.2 2.8.1 3.1.8.8 1.2 1.8 1.2 3.1 0 4.4-2.7 5.4-5.4 5.7.4.4.8 1.1.8 2.2v3c0 .4.2.7.8.6A11.4 11.4 0 0 0 12 .8Z" />
                    </svg>

                    {authRedirecting
                      ? COPY.signingIn
                      : COPY.githubSignIn}
                  </button>

                </section>
              ) : null}
            </div>
          )}
        </div>
      </nav>
    </header>
  );
}

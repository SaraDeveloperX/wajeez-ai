import type { ReactNode } from "react";

// One 24px outline system for the landing page, without a runtime dependency.
const shapes = {
  github: <><path d="M9 19c-4.3 1.3-4.3-2.2-6-2.7M15 22v-3.4a3 3 0 0 0-.8-2.3c2.7-.3 5.5-1.3 5.5-6a4.7 4.7 0 0 0-1.3-3.2 4.3 4.3 0 0 0-.1-3.2s-1-.3-3.3 1.2a11.4 11.4 0 0 0-6 0C6.7 3.6 5.7 3.9 5.7 3.9a4.3 4.3 0 0 0-.1 3.2A4.7 4.7 0 0 0 4.3 10c0 4.7 2.8 5.7 5.5 6A3 3 0 0 0 9 18.3V22" /></>,
  arrowRight: <><path d="M5 12h14m-6-6 6 6-6 6" /></>,
  fileText: <><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8Z" /><path d="M14 2v6h6M8 13h8M8 17h6" /></>,
  route: <><circle cx="6" cy="5" r="3" /><circle cx="18" cy="19" r="3" /><path d="M9 5h8a4 4 0 0 1 0 8H7a3 3 0 0 0 0 6h8" /></>,
  network: <><rect x="9" y="2" width="6" height="6" rx="1" /><rect x="2" y="16" width="6" height="6" rx="1" /><rect x="16" y="16" width="6" height="6" rx="1" /><path d="M12 8v4M5 16v-4h14v4" /></>,
  messageSquare: <path d="M21 15a2 2 0 0 1-2 2H7l-5 4V5a2 2 0 0 1 2-2h15a2 2 0 0 1 2 2Z" />,
  link: <><path d="M9 17H7A5 5 0 0 1 7 7h2" /><path d="M15 7h2a5 5 0 1 1 0 10h-2" /><path d="M8 12h8" /></>,
  layers: <><path d="m12 3 10 5-10 5L2 8Zm-10 9 10 5 10-5M2 16l10 5 10-5" /></>,
  x: <path d="m6 6 12 12M6 18 18 6" />,
  loader: <path d="M20 12a8 8 0 1 1-8-8" />,
} satisfies Record<string, ReactNode>;

export type OutlineIconName = keyof typeof shapes;

export default function OutlineIcon({
  name,
  className = "h-5 w-5",
}: {
  name: OutlineIconName;
  className?: string;
}) {
  return (
    <svg
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.75"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      focusable="false"
      className={className}
    >
      {shapes[name]}
    </svg>
  );
}

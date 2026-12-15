import type { Metadata } from "next";
import "./globals.css";

const title = "Wajeez AI GitHub Analyzer";
const description =
  "Understand public GitHub repositories faster. Wajeez shows what matters, where to start, and helps you explore the codebase.";
const socialDescription =
  "Understand public GitHub repositories faster. See what matters, where to start, and explore the codebase.";

const configuredSiteUrl = (() => {
  const value = process.env.NEXT_PUBLIC_SITE_URL?.trim();
  if (!value) return null;

  try {
    const url = new URL(value);
    return url.protocol === "https:" || url.protocol === "http:" ? url : null;
  } catch {
    return null;
  }
})();

const indexingEnabled =
  process.env.VERCEL_ENV === "production" &&
  process.env.NEXT_PUBLIC_ALLOW_INDEXING === "true" &&
  configuredSiteUrl !== null;

export const metadata: Metadata = {
  metadataBase: configuredSiteUrl ?? undefined,
  title: {
    default: title,
    template: "%s | Wajeez",
  },
  description,
  applicationName: "Wajeez",
  keywords: [
    "AI GitHub analyzer",
    "GitHub repository analysis",
    "codebase understanding",
    "developer tools",
    "repository explorer",
    "AI code analysis",
  ],
  creator: "Wajeez",
  publisher: "Wajeez",
  category: "developer tools",
  icons: {
    icon: [{ url: "/icon.svg", type: "image/svg+xml", sizes: "any" }],
  },
  alternates: configuredSiteUrl ? { canonical: "/" } : undefined,
  openGraph: {
    siteName: "Wajeez",
    title,
    description: socialDescription,
    type: "website",
    locale: "en_US",
    url: configuredSiteUrl ? "/" : undefined,
  },
  twitter: {
    card: "summary",
    title,
    description: socialDescription,
  },
  robots: indexingEnabled
    ? {
        index: true,
        follow: true,
        googleBot: {
          index: true,
          follow: true,
          "max-image-preview": "large",
          "max-snippet": -1,
          "max-video-preview": -1,
        },
      }
    : {
        index: false,
        follow: false,
        noarchive: true,
        googleBot: {
          index: false,
          follow: false,
          noimageindex: true,
        },
      },
};

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html
      lang="en"
      dir="ltr"
      className="antialiased"
    >
      <body className="bg-[var(--bg-page)] text-[var(--text-main)]">
        {children}
      </body>
    </html>
  );
}

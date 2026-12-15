import type { MetadataRoute } from "next";

const getSiteUrl = () => {
  const value = process.env.NEXT_PUBLIC_SITE_URL?.trim();
  if (!value) return null;

  try {
    const url = new URL(value);
    return url.protocol === "https:" || url.protocol === "http:" ? url : null;
  } catch {
    return null;
  }
};

export default function robots(): MetadataRoute.Robots {
  const siteUrl = getSiteUrl();
  // Requiring an explicit flag keeps staging closed even when it is the
  // "production" deployment of a separate Vercel staging project.
  const indexingEnabled =
    process.env.VERCEL_ENV === "production" &&
    process.env.NEXT_PUBLIC_ALLOW_INDEXING === "true" &&
    siteUrl !== null;

  if (!indexingEnabled) {
    return {
      rules: {
        userAgent: "*",
        disallow: "/",
      },
    };
  }

  return {
    rules: {
      userAgent: "*",
      allow: "/",
    },
    sitemap: new URL("/sitemap.xml", siteUrl).toString(),
    host: siteUrl.origin,
  };
}

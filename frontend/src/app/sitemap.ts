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

export default function sitemap(): MetadataRoute.Sitemap {
  const siteUrl = getSiteUrl();
  const indexingEnabled =
    process.env.VERCEL_ENV === "production" &&
    process.env.NEXT_PUBLIC_ALLOW_INDEXING === "true" &&
    siteUrl !== null;

  if (!indexingEnabled) return [];

  return [
    {
      url: siteUrl.toString(),
      changeFrequency: "weekly",
      priority: 1,
    },
  ];
}

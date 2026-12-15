"use client";
import { useState } from "react";

/** Keep the original wording available while showing a short, verbatim lead. */
export default function CompactText({ value, limit = 150 }: { value: string; limit?: number }) {
  const [expanded, setExpanded] = useState(false);
  if (value.length <= limit) return <span>{value}</span>;
  const sentence = value.match(/^.*?[.!?](?:\s|$)/)?.[0]?.trim();
  const cut = value.lastIndexOf(" ", limit);
  const lead = sentence && sentence.length <= limit
    ? sentence
    : `${value.slice(0, cut > 0 ? cut : limit).trimEnd()}…`;
  return <span className="results-compact-text">
    <span dir="auto">{expanded ? value : lead}</span>{" "}
    <button type="button" aria-expanded={expanded} onClick={() => setExpanded(!expanded)}>{expanded ? "Read less" : "Read more"}</button>
  </span>;
}

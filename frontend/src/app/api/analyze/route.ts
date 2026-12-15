import { createApiProxyHandler } from "@/lib/server/apiProxy";

export const runtime = "nodejs";
export const maxDuration = 120;
export const POST = createApiProxyHandler("/api/analyze");
export const OPTIONS = POST;

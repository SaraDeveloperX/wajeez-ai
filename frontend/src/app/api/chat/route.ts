import { createApiProxyHandler } from "@/lib/server/apiProxy";

export const runtime = "nodejs";
export const maxDuration = 60;
export const POST = createApiProxyHandler("/api/chat");
export const OPTIONS = POST;

/**
 * The bridge route: one catch-all under `/api/[...path]`.
 *
 * Two lines of framework and nothing else: hand the request's cookie
 * store to the bridge core, which validates, gates and streams. The core
 * is tested without a server; this file only adapts Next's objects.
 */

import { cookies } from "next/headers";
import type { NextRequest } from "next/server";

import { bridgeRequest } from "@/lib/api/bridge";
import { routeCookieAdapter, applyPendingHeaders } from "@/lib/supabase/next-adapters";

export const dynamic = "force-dynamic";

async function handle(
  request: NextRequest,
  context: { params: Promise<{ path: string[] }> },
): Promise<Response> {
  const { path } = await context.params;
  const url = new URL(request.url);
  const cookieStore = await cookies();
  const { adapter, pendingHeaders } = routeCookieAdapter(cookieStore);
  const response = await bridgeRequest(
    {
      method: request.method,
      segments: path,
      rawPathname: url.pathname,
      search: url.search,
      headers: request.headers,
      body: request.body,
      signal: request.signal,
    },
    { adapter },
  );
  // A session refreshed mid-read hands cache-prevention headers over;
  // they belong on this response too, without overriding the backend's.
  applyPendingHeaders(response, pendingHeaders);
  return response;
}

export const GET = handle;
export const POST = handle;
export const PATCH = handle;
export const PUT = handle;
export const DELETE = handle;

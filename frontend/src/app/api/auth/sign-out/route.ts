/**
 * `POST /api/auth/sign-out`: end the session everywhere.
 *
 * Origin-checked first, like every state-changing route; the tested core
 * revokes at the provider and clears the cookies. The library's
 * cache-prevention headers are stamped on the answer.
 */

import { cookies } from "next/headers";
import type { NextRequest } from "next/server";

import { handleSignOutRoute } from "@/lib/auth/sign-out-route";
import { routeCookieAdapter, applyPendingHeaders } from "@/lib/supabase/next-adapters";

export const dynamic = "force-dynamic";

export async function POST(request: NextRequest): Promise<Response> {
  const cookieStore = await cookies();
  const { adapter, pendingHeaders } = routeCookieAdapter(cookieStore);
  const response = await handleSignOutRoute(adapter, {
    origin: request.headers.get("origin"),
  });
  applyPendingHeaders(response, pendingHeaders);
  return response;
}

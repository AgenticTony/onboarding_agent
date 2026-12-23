/**
 * The landing's project reads (WO-10 AC-4): server-side, through the
 * same bridge machinery the shells use.
 *
 * Two reads, one rule: the server's word stands. A project the caller
 * cannot see is not found (the backend's 404, which does not say whether
 * the id exists); a backend that cannot be asked is unknown, never
 * "not found"; a project id that is not one is refused before any
 * request, so nothing a caller crafts can steer a redirect.
 */

import { bridgeRequest, type BridgeCall } from "@/lib/api/bridge";
import { isProjectId } from "@/lib/api/project-id";
import type { SupabaseCookieAdapter } from "@/lib/supabase/client";

/** One project, as the landing needs it. */
export interface LandingProject {
  id: string;
  title: string;
  status: string;
}

/** What reading the client's own project list decides. */
export type OwnProjectResult =
  | { ok: true; path: string }
  | { ok: false; reason: "no-project" | "no-session" | "unreachable" };

/** What reading one project for the landing decides. */
export type LandingProjectResult =
  | { ok: true; project: LandingProject }
  | { ok: false; reason: "not-found" | "no-session" | "unreachable" };

/** One bridged GET, as the route handler sees it. */
function get(segments: string[]): BridgeCall {
  return {
    method: "GET",
    segments,
    rawPathname: `/api/${segments.join("/")}`,
    search: "",
    headers: new Headers(),
    body: null,
  };
}

/**
 * Read the client's own project list and decide where `/p` lands.
 *
 * Exactly one project is the way in; none, or several, is not a project
 * to guess. An answer that is not a list of well-formed projects is not
 * trusted.
 *
 * @param adapter - The request's cookie adapter.
 * @param options - `fetch` replaces the transport (tests).
 * @returns The `/p/{id}` path, or the reason there is none.
 */
export async function fetchOwnProjectPath(
  adapter: SupabaseCookieAdapter,
  options: { fetch?: typeof globalThis.fetch } = {},
): Promise<OwnProjectResult> {
  const response = await bridgeRequest(get(["v1", "projects"]), {
    adapter,
    fetch: options.fetch,
  });
  if (response.status === 401) {
    return { ok: false, reason: "no-session" };
  }
  if (!response.ok) {
    return { ok: false, reason: "unreachable" };
  }
  let rows: unknown;
  try {
    rows = await response.json();
  } catch {
    return { ok: false, reason: "unreachable" };
  }
  if (!Array.isArray(rows)) {
    return { ok: false, reason: "unreachable" };
  }
  const projects: LandingProject[] = [];
  for (const row of rows) {
    const project = rowOf(row);
    if (project === null) {
      // An answer that is not a list of projects is not a decision about
      // the caller's projects: unknown, never "none".
      return { ok: false, reason: "unreachable" };
    }
    projects.push(project);
  }
  if (projects.length !== 1) {
    // Zero projects, or several: nowhere to land, and never a guess.
    return { ok: false, reason: "no-project" };
  }
  const id = (projects[0] as LandingProject).id;
  return { ok: true, path: `/p/${id}` };
}

/**
 * Read one project for the landing, for the client the session says is
 * asking.
 *
 * @param adapter - The request's cookie adapter.
 * @param input - `projectId` is the path's id; `fetch` replaces the
 *   transport (tests).
 * @returns The project, or the reason it is not shown.
 */
export async function fetchLandingProject(
  adapter: SupabaseCookieAdapter,
  input: { projectId: string; fetch?: typeof globalThis.fetch },
): Promise<LandingProjectResult> {
  if (!isProjectId(input.projectId)) {
    // Not a project id: refused before any request, so nothing crafted
    // can steer the page or reach the backend.
    return { ok: false, reason: "not-found" };
  }
  const response = await bridgeRequest(get(["v1", "projects", input.projectId]), {
    adapter,
    fetch: input.fetch,
  });
  if (response.status === 404 || response.status === 403) {
    return { ok: false, reason: "not-found" };
  }
  if (response.status === 401) {
    return { ok: false, reason: "no-session" };
  }
  if (!response.ok) {
    return { ok: false, reason: "unreachable" };
  }
  let row: unknown;
  try {
    row = await response.json();
  } catch {
    return { ok: false, reason: "unreachable" };
  }
  const project = rowOf(row);
  if (project === null || project.id.toLowerCase() !== input.projectId.toLowerCase()) {
    return { ok: false, reason: "unreachable" };
  }
  return { ok: true, project };
}

/** One row as a project, or null when it is not one. */
function rowOf(row: unknown): LandingProject | null {
  if (typeof row !== "object" || row === null) {
    return null;
  }
  const { id, title, status } = row as { id?: unknown; title?: unknown; status?: unknown };
  if (typeof id !== "string" || !isProjectId(id)) {
    return null;
  }
  if (typeof title !== "string" || typeof status !== "string") {
    return null;
  }
  return { id, title, status };
}

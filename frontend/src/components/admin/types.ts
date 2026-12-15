/**
 * The backend's admin surface, as the browser types it (WO-09).
 *
 * Each shape mirrors the pydantic response model of the route it reads,
 * field for field: `ProjectResponse`, `ClientResponse`,
 * `InvitationResponse` and `MeResponse`. No token material ever appears
 * here — the raw invitation token exists only inside the one creation
 * response, which is why that type is separate and never stored.
 */

/** One project row, as `GET/POST /api/v1/admin/projects` answers. */
export interface ProjectRow {
  id: string;
  client_id: string;
  title: string;
  description: string | null;
  status: string;
  created_at: string;
}

/** One client row, as `GET/POST /api/v1/admin/clients` answers. */
export interface ClientRow {
  id: string;
  name: string;
  contact_email: string | null;
  created_at: string;
}

/** One invitation row, as the list answers it — no token material. */
export interface InvitationRow {
  id: string;
  project_id: string;
  email: string;
  role: string;
  expires_at: string;
  created_at: string;
  accepted_at: string | null;
  revoked_at: string | null;
}

/** The one creation response that carries the raw token, exactly once. */
export interface InvitationCreatedRow extends InvitationRow {
  invitation_url: string;
}

/** The caller's own identity, as `GET /v1/auth/me` answers it. */
export interface MeRow {
  user_id: string;
  kind: string;
  role: string;
  organisation_id: string;
  project_ids: string[];
}

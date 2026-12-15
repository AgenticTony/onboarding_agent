"use client";

/**
 * The admin screen (WO-09): the organisation's projects with their
 * status, client and created date; the creation forms; and, for the
 * project chosen in the list, its invitations.
 *
 * Everything goes through `apiFetch`, the one door to the API, on the
 * three reads the screen needs (`/v1/auth/me` for the role the revoke
 * rule reads, the clients for the names and the select, the projects
 * for the list). Empty, loading and error are three designed states,
 * and the error one offers the retry that re-asks.
 */

import { useCallback, useEffect, useState } from "react";

import { useT } from "@/i18n/useT";
import { apiFetchJson } from "@/lib/api/apiFetch";
import { Button } from "@/components/ui/button";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "./table";
import { ClientDialog } from "./client-dialog";
import { ProjectDialog } from "./project-dialog";
import { InvitationsPanel } from "./invitations-panel";
import {
  formatDate,
  projectStatusLabel,
  sortProjectsNewestFirst,
} from "./derivers";
import type { ClientRow, MeRow, ProjectRow } from "./types";

/** The screen's whole load state: one of three shapes, never mixed. */
type LoadPhase =
  | { kind: "loading" }
  | { kind: "error" }
  | { kind: "ready"; projects: ProjectRow[]; clients: ClientRow[]; role: string };

/**
 * The screen. Accepts a `fetchImpl` so tests can replace the transport;
 * the prop never reaches production use.
 */
export function AdminProjectsScreen({ fetchImpl }: { fetchImpl?: typeof globalThis.fetch }) {
  const t = useT().admin;
  const [phase, setPhase] = useState<LoadPhase>({ kind: "loading" });
  const [clientOpen, setClientOpen] = useState(false);
  const [projectOpen, setProjectOpen] = useState(false);
  const [selectedId, setSelectedId] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      const [me, clients, projects] = await Promise.all([
        apiFetchJson<MeRow>("/v1/auth/me", {}, { fetch: fetchImpl }),
        apiFetchJson<ClientRow[]>("/v1/admin/clients", {}, { fetch: fetchImpl }),
        apiFetchJson<ProjectRow[]>("/v1/admin/projects", {}, { fetch: fetchImpl }),
      ]);
      setPhase({
        kind: "ready",
        projects: sortProjectsNewestFirst(projects),
        clients,
        role: me.role,
      });
    } catch {
      setPhase({ kind: "error" });
    }
  }, [fetchImpl]);

  useEffect(() => {
    // Reading the API on mount is the effect's subscription to an external
    // system; every setState in `load` sits behind an `await`, none runs in
    // the effect's own tick. The rule cannot see through the async call.
    // eslint-disable-next-line react-hooks/set-state-in-effect -- mount-time read of an external API; every setState in `load` sits behind an await
    void load();
  }, [load]);

  /** The retry a person clicks: it shows the loading state again by hand
   * (the mount already starts in it; setting it inside the effect would
   * cascade renders). */
  const retry = (): void => {
    setPhase({ kind: "loading" });
    void load();
  };

  const onClientCreated = (client: ClientRow): void => {
    setPhase((previous) =>
      previous.kind === "ready" ? { ...previous, clients: [...previous.clients, client] } : previous,
    );
  };

  const onProjectCreated = (project: ProjectRow): void => {
    setPhase((previous) =>
      previous.kind === "ready"
        ? { ...previous, projects: sortProjectsNewestFirst([project, ...previous.projects]) }
        : previous,
    );
    setSelectedId(project.id);
  };

  if (phase.kind === "loading") {
    return (
      <div>
        <h1 className="text-display text-ink">{t.projectsHeading}</h1>
        <p className="text-ink-muted" role="status">{t.loading}</p>
      </div>
    );
  }

  if (phase.kind === "error") {
    return (
      <div>
        <h1 className="text-display text-ink">{t.projectsHeading}</h1>
        <div className="flex flex-col items-start gap-2">
          <p className="text-danger" role="alert">{t.loadError}</p>
          <Button variant="outline" onClick={retry}>{t.retry}</Button>
        </div>
      </div>
    );
  }

  const selected = phase.projects.find((project) => project.id === selectedId) ?? null;
  const clientName = (clientId: string): string =>
    phase.clients.find((client) => client.id === clientId)?.name ?? clientId;
  // The order's rule for who is offered revocation; the server decides
  // for real, and a refusal renders inline.
  const canRevoke = phase.role === "owner" || phase.role === "admin";

  return (
    <div className="flex flex-col gap-8">
      <section className="flex flex-col gap-4" aria-labelledby="projects-heading">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h1 id="projects-heading" className="text-display text-ink">{t.projectsHeading}</h1>
            <p className="text-sm text-ink-muted">{t.projectsIntro}</p>
          </div>
          <div className="flex flex-wrap gap-2">
            <ClientDialog
              open={clientOpen}
              onOpenChange={setClientOpen}
              trigger={<Button variant="outline">{t.newClient}</Button>}
              clients={phase.clients}
              onCreated={onClientCreated}
              fetchImpl={fetchImpl}
            />
            <ProjectDialog
              open={projectOpen}
              onOpenChange={setProjectOpen}
              trigger={<Button>{t.newProject}</Button>}
              clients={phase.clients}
              onCreated={onProjectCreated}
              fetchImpl={fetchImpl}
            />
          </div>
        </div>

        {phase.projects.length === 0 ? (
          <p className="text-ink-muted">{t.emptyProjects}</p>
        ) : (
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead scope="col" /* i18n-ok: HTML axis token, not copy */>{t.columnProject}</TableHead>
                <TableHead scope="col" /* i18n-ok: HTML axis token, not copy */>{t.columnClient}</TableHead>
                <TableHead scope="col" /* i18n-ok: HTML axis token, not copy */>{t.columnStatus}</TableHead>
                <TableHead scope="col" /* i18n-ok: HTML axis token, not copy */>{t.columnCreated}</TableHead>
                <TableHead scope="col" /* i18n-ok: HTML axis token, not copy */><span className="sr-only">{t.columnActions}</span></TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {phase.projects.map((project) => (
                <TableRow key={project.id}>
                  <TableCell label={t.columnProject} className="font-medium text-ink">
                    {project.title}
                  </TableCell>
                  <TableCell label={t.columnClient}>{clientName(project.client_id)}</TableCell>
                  <TableCell label={t.columnStatus}>
                    {projectStatusLabel(t.status, project.status)}
                  </TableCell>
                  <TableCell label={t.columnCreated}>{formatDate(project.created_at)}</TableCell>
                  <TableCell label={t.columnActions}>
                    <Button
                      variant="outline"
                      aria-pressed={selectedId === project.id}
                      onClick={() => setSelectedId(project.id === selectedId ? null : project.id)}
                    >
                      {t.viewInvitations}
                    </Button>
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        )}
      </section>

      {selected !== null ? (
        // Keyed by the project: switching projects unmounts the panel, so
        // one project's list, failure or in-flight answer can never land
        // on another's (AC-4).
        <InvitationsPanel key={selected.id} project={selected} canRevoke={canRevoke} fetchImpl={fetchImpl} />
      ) : null}
    </div>
  );
}

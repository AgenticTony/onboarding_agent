/**
 * The forms' Zod schemas (WO-09).
 *
 * One schema per form, and the contract tests import the same module, so
 * a test cannot drift from what the user meets. The caps are the
 * backend's own (`ClientCreate`, `ProjectCreate`, `InvitationCreate`):
 * the browser validates for speed and the server's word stays final.
 * Messages are tokens, mapped to dictionary copy in the components.
 */

import { z } from "zod";

/** The client form: one name, one optional contact email. */
export const ClientCreateSchema = z.object({
  name: z
    .string()
    .trim()
    .min(1, { message: "required" })
    .max(120, { message: "tooLong" }),
  contact_email: z.union([
    z.literal(""),
    z.email({ message: "invalid" }).max(255, { message: "tooLong" }),
  ]),
});

/** The client form's values. */
export type ClientCreateValues = z.infer<typeof ClientCreateSchema>;

/** The project form: one client of the organisation, a title, a description. */
export const ProjectCreateSchema = z.object({
  client_id: z.string().min(1, { message: "required" }),
  title: z
    .string()
    .trim()
    .min(1, { message: "required" })
    .max(200, { message: "tooLong" }),
  description: z.string().max(20_000, { message: "tooLong" }),
});

/** The project form's values. */
export type ProjectCreateValues = z.infer<typeof ProjectCreateSchema>;

/** The invitation form: one email, one expiry in whole days (1–90). */
export const InvitationCreateSchema = z.object({
  email: z
    .string()
    .trim()
    .min(1, { message: "required" })
    .max(254)
    .pipe(z.email({ message: "invalid" })),
  expiry_in_days: z
    .number()
    .int({ message: "invalid" })
    .min(1, { message: "invalid" })
    .max(90, { message: "invalid" }),
});

/** The invitation form's values. */
export type InvitationCreateValues = z.infer<typeof InvitationCreateSchema>;

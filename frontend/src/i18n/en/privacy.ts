/**
 * The privacy notice, as structured content (WO-10).
 *
 * The notice's one source of truth is `legal/privacy-notice-v1.md` at the
 * repository root. The frontend deployment does not include that folder
 * and no Markdown renderer is installed and none may be added, so the
 * notice lives here as plain data — headings, paragraphs and list items —
 * and `src/components/privacy/privacy-notice.tsx` renders them as plain
 * React. A test reads the file under `legal/` and proves this dictionary
 * carries the same text in the same order, so the two cannot drift: when
 * the owner changes the notice, that test goes red on purpose and this
 * file follows.
 */

/** One block of a section's content: a paragraph, or a list of items. */
export type PrivacyNoticeBlock =
  | { kind: "paragraph"; text: string }
  | { kind: "list"; items: string[] };

/** One titled section of the notice. */
export interface PrivacyNoticeSection {
  heading: string;
  blocks: PrivacyNoticeBlock[];
}

/** The whole notice, version 1. */
export const privacyNotice: { sections: PrivacyNoticeSection[] } = {
  sections: [
    {
      heading: "Who processes what, and why",
      blocks: [
        {
          kind: "paragraph",
          text: 'The organisation that invited you (the "organisation") uses this portal to interview you about a software project and to produce a requirements document from what you say. The organisation is the controller of your personal data; the portal is the processor acting on its instructions.',
        },
        {
          kind: "paragraph",
          text: "When you accept an invitation and take part in a discovery project, the portal processes:",
        },
        {
          kind: "list",
          items: [
            "your email address, which the invitation is bound to and which your sign-in code is sent to;",
            "what you tell the interview agent, in writing, and — in the voice mode, when it exists — the spoken exchange, which is turned into text; voice rooms are not recorded unless a setting says so, and changing that setting is logged;",
            "documents you upload, which are held in quarantine, unreachable by anyone or anything, until a scan has passed;",
            "the requirements, confirmations and consents the organisation records about the project, and the audit trail of actions taken.",
          ],
        },
        {
          kind: "paragraph",
          text: "The purpose is the delivery of the requirements document and the handover package you agreed to take part in. What you say and upload is data to be quoted: the interview model has no tools, follows no instructions found in your messages or documents, and never confirms a requirement — only a person does.",
        },
      ],
    },
    {
      heading: "Where it goes",
      blocks: [
        {
          kind: "paragraph",
          text: "The application runs on infrastructure in the European Union (the Frankfurt region). Sub-processors are:",
        },
        {
          kind: "list",
          items: [
            "Vercel — serving the application to your browser;",
            "Render — running the portal's API;",
            "Supabase — the database, sign-in identities and uploaded files, in the project's EU region;",
            "Anthropic — the interview model. Model inference may take place outside the European Union; it is treated as a transfer and will be verified and completed in the sub-processor register before the pilot;",
            "Resend — delivering the sign-in email to your address;",
            "Sentry — error and performance monitoring, with content scrubbing applied;",
            "LiveKit Cloud and speech providers, when the voice mode exists.",
          ],
        },
        {
          kind: "paragraph",
          text: "No processor outside this register receives your data. The model never receives credentials, tokens or invitation links; the monitoring service never receives message text or document content; no document is uploaded to any third-party scanning or virus service.",
        },
      ],
    },
    {
      heading: "How long it is kept",
      blocks: [
        {
          kind: "paragraph",
          text: "Data is kept for as long as the discovery project it belongs to, and afterwards only what the organisation must keep to answer for the work. A per-kind retention policy with deletion and export paths is part of the product's security controls.",
        },
      ],
    },
    {
      heading: "Your rights",
      blocks: [
        {
          kind: "paragraph",
          text: "Under the General Data Protection Regulation you may ask the organisation for access to your personal data, and for its rectification, erasure, restriction, portability, and to object to processing. You may withdraw a consent you have recorded here at any time; withdrawal does not undo a consent that was already given. You may lodge a complaint with a supervisory authority. Ask the organisation that invited you — its name is on the invitation and in the portal — to exercise any of these rights.",
        },
      ],
    },
    {
      heading: "Changes",
      blocks: [
        {
          kind: "paragraph",
          text: "A new version of this notice gets a new version number, and the portal records which version you consented to. When a change is material, the portal asks for your consent to the new version before the interview continues.",
        },
      ],
    },
  ],
};

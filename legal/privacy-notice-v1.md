# Privacy notice — DRAFT for the owner's review (version 1)

Status: this is a working draft prepared for work order WO-07. It is
written from the project's architecture and product documents alone;
the owner reviews and completes it before any client is invited, and
a reviewed notice is dated and, where required, filed. Nothing in it
is legal advice.

## Who processes what, and why

The organisation that invited you (the "organisation") uses this
portal to interview you about a software project and to produce a
requirements document from what you say. The organisation is the
controller of your personal data; the portal is the processor acting
on its instructions.

When you accept an invitation and take part in a discovery project,
the portal processes:

- your email address, which the invitation is bound to and which your
  sign-in code is sent to;
- what you tell the interview agent, in writing, and — in the voice
  mode, when it exists — the spoken exchange, which is turned into
  text; voice rooms are not recorded unless a setting says so, and
  changing that setting is logged;
- documents you upload, which are held in quarantine, unreachable by
  anyone or anything, until a scan has passed;
- the requirements, confirmations and consents the organisation
  records about the project, and the audit trail of actions taken.

The purpose is the delivery of the requirements document and the
handover package you agreed to take part in. What you say and upload
is data to be quoted: the interview model has no tools, follows no
instructions found in your messages or documents, and never confirms
a requirement — only a person does.

## Where it goes

The application runs on infrastructure in the European Union (the
 Frankfurt region). Sub-processors are:

- Vercel — serving the application to your browser;
- Render — running the portal's API;
- Supabase — the database, sign-in identities and uploaded files, in
  the project's EU region;
- Anthropic — the interview model. Model inference may take place
  outside the European Union; it is treated as a transfer and will be
  verified and completed in the sub-processor register before the
  pilot;
- Resend — delivering the sign-in email to your address;
- Sentry — error and performance monitoring, with content scrubbing
  applied;
- LiveKit Cloud and speech providers, when the voice mode exists.

No processor outside this register receives your data. The model never
receives credentials, tokens or invitation links; the monitoring
service never receives message text or document content; no document
is uploaded to any third-party scanning or virus service.

## How long it is kept

Data is kept for as long as the discovery project it belongs to, and
afterwards only what the organisation must keep to answer for the
work. A per-kind retention policy with deletion and export paths is
part of the product's security controls.

## Your rights

Under the General Data Protection Regulation you may ask the
organisation for access to your personal data, and for its
rectification, erasure, restriction, portability, and to object to
processing. You may withdraw a consent you have recorded here at any
time; withdrawal does not undo a consent that was already given. You
may lodge a complaint with a supervisory authority. Ask the
organisation that invited you — its name is on the invitation and in
the portal — to exercise any of these rights.

## Changes

A new version of this notice gets a new version number, and the
portal records which version you consented to. When a change is
material, the portal asks for your consent to the new version before
the interview continues.

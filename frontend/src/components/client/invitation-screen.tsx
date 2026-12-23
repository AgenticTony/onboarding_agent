"use client";

/**
 * The invitation screen (WO-10): what a link opens, the consent, the
 * sign-in by emailed code, and the acceptance that follows.
 *
 * The client never types or edits an address. The page holds its token
 * from its own address, shows the preview's three facts with the mailbox
 * masked, and sends nothing until the consent box is ticked. Sign-in is
 * asked from the application's own route handlers, which take the
 * invited address from the portal and call the provider for it alone;
 * this page never sees the address, and never could — there is no field
 * for one.
 *
 * The states are designed, each with its own copy: loading, the four
 * invitation statuses, an unknown link, a service that cannot be asked,
 * a busy one, the code entry with its waiting time, and the ways the
 * journey can stop (a refusal that names nothing, a service that cannot
 * be reached, a session that ended), each with a way on: a retry, and a
 * fresh code when the session was not made here. The server's word is final
 * everywhere: a refusal renders where the client is looking, with the
 * request id, and never reveals which condition failed.
 *
 * Consent is recorded only when the person ticked the box on this page.
 * A client coming back to an accepted invitation is not shown the box, so
 * nothing is recorded in their name: a consent must be to the notice its
 * holder saw, and the notice may have changed since.
 *
 * After acceptance the token leaves the address bar: a replacement, not
 * a push, to `/p/{projectId}` and nothing else — the id is validated
 * before the browser is sent anywhere, so nothing the backend says can
 * steer the page off this origin's project route.
 */

import { useEffect, useRef, useState } from "react";
import { useRouter } from "next/navigation";

import { interpolate } from "@/i18n";
import { useT } from "@/i18n/useT";
import { ApiError } from "@/lib/api/errors";
import {
  acceptInvitation,
  fetchInvitationPreview,
  isInvitationToken,
  recordConsent,
  RESEND_WINDOW_SECONDS,
  requestInvitationCode,
  verifyInvitationCode,
  type InvitationPreview,
} from "@/lib/api/invitation";
import { isProjectId } from "@/lib/api/project-id";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { PrivacyNotice } from "@/components/privacy/privacy-notice";

/** The ids the message and the hint are known by. */
const MESSAGE_ID = "invite-message";
const CODE_HINT_ID = "invite-code-hint";
const CONSENT_ID = "invite-consent";

/** What the preview call left the page with. */
type Load =
  | { kind: "loading" }
  | { kind: "loaded"; preview: InvitationPreview }
  | { kind: "offline" }
  | { kind: "unavailable" }
  | { kind: "rate-limited"; seconds?: number }
  | { kind: "not-found" };

/**
 * Where the journey is: the consent form, the code entry, an acceptance
 * that stopped and can be tried again, or done.
 */
type Step = "form" | "code" | "accept" | "done";

/** One message the page is showing, announced where the client looks. */
interface Message {
  kind:
    | "consent-required"
    | "code-rejected"
    | "code-not-sent"
    | "verify-unavailable"
    | "refused"
    | "refused-no-id"
    | "accept-unavailable"
    | "session-ended"
    | "rate-limited";
  text: string;
}

/**
 * The screen, testable without the Next router.
 *
 * @param props - `token` is the invitation token from the page's address;
 *   `hasSession` is the server's cookie-presence reading of the request;
 *   `replace` is where navigations go (the Next router wires it in
 *   {@link InvitationScreen}); `fetchImpl` replaces the transport
 *   (tests).
 */
export function InvitationFlow(props: {
  token: string;
  hasSession: boolean;
  replace?: (href: string) => void;
  fetchImpl?: typeof globalThis.fetch;
}): React.ReactElement {
  const t = useT().invite;
  // A value that is not a token's shape was never a link anyone was sent:
  // it is unknown from the first render, and the portal is asked nothing.
  const [load, setLoad] = useState<Load>(() =>
    isInvitationToken(props.token) ? { kind: "loading" } : { kind: "not-found" });
  const [step, setStep] = useState<Step>("form");
  const [consent, setConsent] = useState(false);
  const [code, setCode] = useState("");
  const [codeSent, setCodeSent] = useState(false);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<Message | null>(null);
  const [secondsLeft, setSecondsLeft] = useState<number | null>(null);
  const [sessionBroken, setSessionBroken] = useState(false);
  const [verifiedHere, setVerifiedHere] = useState(false);
  const inFlight = useRef(false);
  const replaced = useRef(false);
  const checkboxRef = useRef<HTMLInputElement>(null);
  const codeRef = useRef<HTMLInputElement>(null);
  const messageRef = useRef<HTMLDivElement>(null);
  const options = props.fetchImpl === undefined ? {} : { fetch: props.fetchImpl };

  // The preview: asked once, when the token has a link's shape.
  useEffect(() => {
    if (!isInvitationToken(props.token)) return;
    let cancelled = false;
    fetchInvitationPreview(props.token, options)
      .then((preview) => {
        if (!cancelled) setLoad({ kind: "loaded", preview });
      })
      .catch((error: unknown) => {
        if (cancelled) return;
        setLoad(previewError(error));
      });
    return () => {
      cancelled = true;
    };
    // The options object is rebuilt per render; the fetch it carries is
    // the page's own transport and does not change.
    // eslint-disable-next-line react-hooks/exhaustive-deps -- stable for the page's life
  }, [props.token]);

  // The way back: a client who already holds a session on an accepted
  // invitation is signed straight through — the acceptance route answers
  // for the accepting user alone.
  const autoAccepted = useRef(false);
  useEffect(() => {
    if (
      load.kind === "loaded" && load.preview.status === "used" && props.hasSession &&
      step === "form" && !autoAccepted.current
    ) {
      autoAccepted.current = true;
      void runAcceptance();
    }
    // runAcceptance closes over the state it needs; the gate above is
    // what keeps this from firing twice.
    // eslint-disable-next-line react-hooks/exhaustive-deps -- the gate is the dependency
  }, [load, props.hasSession, step]);

  // The resend countdown: one window, counting down where the client can
  // see it. A reload clears it — the provider's own limit decides when a
  // new code may be asked for, not this page's memory.
  useEffect(() => {
    if (secondsLeft === null) return;
    const timer = setInterval(() => {
      setSecondsLeft((left) => (left === null || left <= 1 ? null : left - 1));
    }, 1_000);
    return () => clearInterval(timer);
  }, [secondsLeft]);

  // Focus follows what needs the person: the code entry when it opens,
  // the message when the journey stops at one.
  useEffect(() => {
    if (step === "code") {
      codeRef.current?.focus();
      return;
    }
    if (
      message !== null &&
      (step === "accept" || message.kind === "refused" || message.kind === "refused-no-id" ||
        message.kind === "accept-unavailable" || message.kind === "session-ended")
    ) {
      messageRef.current?.focus();
    }
  }, [step, message]);

  /** Map one preview failure to its designed state. */
  function previewError(error: unknown): Load {
    if (error instanceof ApiError) {
      // Status 0 is this browser failing to reach the application.
      if (error.status === 0) return { kind: "offline" };
      if (error.status === 429) return { kind: "rate-limited", seconds: error.retryAfter };
      if (error.status >= 500) return { kind: "unavailable" };
      return { kind: "not-found" };
    }
    return { kind: "offline" };
  }

  /** The waiting copy: the seconds when the server named them, else none. */
  function rateLimitedText(seconds: number | undefined): string {
    return seconds === undefined
      ? t.rateLimitedBodyNoTime
      : interpolate(t.rateLimitedBody, { seconds });
  }

  /** What the two sign-in routes' refusals have in common, or null. */
  function signInRefusal(error: unknown): Message | null {
    if (!(error instanceof ApiError)) return null;
    if (error.status === 429) {
      return { kind: "rate-limited", text: rateLimitedText(error.retryAfter) };
    }
    if (error.code === "invitation_refused") {
      return { kind: "refused", text: withRequestId(t.refused, error.requestId, t.refusedNoId) };
    }
    return null;
  }

  /** Why no code was sent, as the client sees it. */
  function sendError(error: unknown): Message {
    return signInRefusal(error) ?? { kind: "code-not-sent", text: t.codeNotSent };
  }

  /** Why the typed code did not sign the client in. */
  function verifyError(error: unknown): Message {
    const refusal = signInRefusal(error);
    if (refusal !== null) return refusal;
    if (error instanceof ApiError && error.code === "code_rejected") {
      return { kind: "code-rejected", text: t.codeRejected };
    }
    return {
      kind: "verify-unavailable",
      text: withRequestId(t.verifyUnavailable, error instanceof ApiError ? error.requestId : ""),
    };
  }

  /** Why the acceptance or the consent stopped, after sign-in. */
  function acceptError(error: unknown): Message {
    if (!(error instanceof ApiError) || error.status === 0 || error.status >= 500) {
      return {
        kind: "accept-unavailable",
        text: withRequestId(t.acceptUnavailable, error instanceof ApiError ? error.requestId : ""),
      };
    }
    if (error.status === 429) {
      return { kind: "rate-limited", text: rateLimitedText(error.retryAfter) };
    }
    if (error.status === 401) return { kind: "session-ended", text: t.sessionEnded };
    return { kind: "refused", text: withRequestId(t.refused, error.requestId, t.refusedNoId) };
  }

  /** One template with its request id, or the id-free twin when there is none. */
  function withRequestId(template: string, requestId: string, without?: string): string {
    if (requestId === "") {
      return without ?? template.replace(/ \(Reference: \{requestId\}\)/, "");
    }
    return interpolate(template, { requestId });
  }

  /** Ask for the code to be emailed. */
  async function askForCode(): Promise<void> {
    setMessage(null);
    setBusy(true);
    try {
      await requestInvitationCode(props.token, options);
      setStep("code");
      setCodeSent(true);
      setSecondsLeft(RESEND_WINDOW_SECONDS);
      setCode("");
    } catch (error) {
      const mapped = sendError(error);
      // A limit is how a page that was reloaded meets the code it already
      // asked for: the entry opens for the one in the inbox, and says that
      // no new one was sent.
      if (mapped.kind === "rate-limited") setStep("code");
      setMessage(mapped);
    } finally {
      setBusy(false);
    }
  }

  /** The sign-in control: gated on consent, explaining itself when it is. */
  function onSignIn(): void {
    if (inFlight.current) return;
    if (load.kind === "loaded" && load.preview.status === "valid" && !consent) {
      setMessage({ kind: "consent-required", text: t.consentRequired });
      checkboxRef.current?.focus();
      return;
    }
    inFlight.current = true;
    void askForCode().finally(() => {
      inFlight.current = false;
    });
  }

  /** Offer the typed code. */
  async function offerCode(): Promise<void> {
    setMessage(null);
    setBusy(true);
    try {
      await verifyInvitationCode(props.token, code, options);
      // The code is spent: from here a retry repeats the acceptance alone.
      setVerifiedHere(true);
      await runAcceptance();
    } catch (error) {
      setMessage(verifyError(error));
    } finally {
      setBusy(false);
    }
  }

  /** The code form's submit: one flight at a time. */
  function onVerify(): void {
    if (inFlight.current || code.length !== 6) return;
    inFlight.current = true;
    void offerCode().finally(() => {
      inFlight.current = false;
    });
  }

  /**
   * Accept the invitation, record the consent given on this page, and land
   * on the project. A failure is shown here, never thrown.
   */
  async function runAcceptance(): Promise<void> {
    setMessage(null);
    setBusy(true);
    try {
      const accepted = await acceptInvitation(props.token, options);
      // The browser is sent nowhere the application did not choose: a
      // project id that is not one is a refusal, and consent is never
      // recorded against it.
      if (!isProjectId(accepted.project_id)) {
        setStep("accept");
        setMessage({ kind: "refused-no-id", text: t.refusedNoId });
        return;
      }
      if (consent) await recordConsent(accepted.project_id, options);
      setStep("done");
      if (!replaced.current) {
        replaced.current = true;
        props.replace?.(`/p/${accepted.project_id}`);
      }
    } catch (error) {
      const mapped = acceptError(error);
      if (mapped.kind === "session-ended") {
        // The way on is a fresh code, not a retry of a dead session:
        // the cookie-presence reading that gated the direct path is
        // spent, and the code path needs no session to start.
        setStep("form");
        setSessionBroken(true);
        setVerifiedHere(false);
      } else {
        setStep("accept");
      }
      setMessage(mapped);
    } finally {
      setBusy(false);
    }
  }

  /** Retry, after the journey stopped at a service it could not reach. */
  function onRetry(): void {
    if (inFlight.current) return;
    inFlight.current = true;
    void runAcceptance().finally(() => {
      inFlight.current = false;
    });
  }

  /** The consent gate for a visitor who already holds a session. */
  function onContinue(): void {
    if (!consent) {
      setMessage({ kind: "consent-required", text: t.consentRequired });
      checkboxRef.current?.focus();
      return;
    }
    onRetry();
  }

  /** The message, announced, focused when the journey stops at it. */
  const messageAlert =
    message === null ? null : (
      <div
        id={MESSAGE_ID}
        ref={messageRef}
        role="alert"
        tabIndex={-1}
        className="min-h-10 break-words rounded-card border border-danger/50 bg-surface-raised px-4 py-3 text-sm text-danger"
      >
        {message.text}
      </div>
    );

  if (load.kind === "loading") {
    return (
      <div className="flex flex-col gap-4">
        <p role="status" className="text-ink-muted">
          {t.loading}
        </p>
      </div>
    );
  }

  if (step === "done") {
    // The navigation has been asked for; this is the moment between the
    // acceptance and the project page opening.
    return (
      <div className="flex flex-col gap-4">
        <p role="status" className="text-ink-muted">
          {t.openingTitle}
        </p>
      </div>
    );
  }

  if (step === "accept") {
    // Signed in, and the acceptance stopped. Trying again repeats only the
    // acceptance and the consent. A session that was not made on this page
    // may belong to someone else, so a fresh code is offered beside it.
    return (
      <div className="flex flex-col gap-4">
        <h1 className="break-words text-display text-ink">{t.acceptStoppedTitle}</h1>
        {message === null ? (
          <p role="status" className="text-ink-muted">
            {t.openingTitle}
          </p>
        ) : (
          messageAlert
        )}
        <div className="flex flex-wrap items-center gap-3">
          <Button type="button" className="w-fit" onClick={onRetry}>
            {t.retry}
          </Button>
          {verifiedHere ? null : (
            <Button type="button" variant="outline" className="w-fit" onClick={onSignIn}>
              {t.sendCode}
            </Button>
          )}
        </div>
      </div>
    );
  }

  if (load.kind === "offline" || load.kind === "unavailable" || load.kind === "rate-limited") {
    const copy =
      load.kind === "offline"
        ? { title: t.offlineTitle, body: t.offlineBody }
        : load.kind === "unavailable"
          ? { title: t.unavailableTitle, body: t.unavailableBody }
          : { title: t.rateLimitedTitle, body: rateLimitedText(load.seconds) };
    return (
      <div className="flex flex-col gap-4">
        <Card>
          <CardHeader>
            <CardTitle>
              <h1>{copy.title}</h1>
            </CardTitle>
          </CardHeader>
          <CardContent className="flex flex-col gap-4 text-sm text-ink-muted">
            <p className="break-words">{copy.body}</p>
            <Button type="button" className="w-fit" onClick={() => void loadPreviewAgain()}>
              {t.retry}
            </Button>
          </CardContent>
        </Card>
      </div>
    );
  }

  if (load.kind === "not-found") {
    return (
      <div className="flex flex-col gap-4">
        <Card>
          <CardHeader>
            <CardTitle>
              <h1>{t.notFoundTitle}</h1>
            </CardTitle>
          </CardHeader>
          <CardContent className="flex flex-col gap-2 text-sm text-ink-muted">
            <p className="break-words">{t.notFoundBody}</p>
            <p className="break-words">{t.contactUnknownHint}</p>
          </CardContent>
        </Card>
      </div>
    );
  }

  const preview = load.preview;
  if (preview.status === "expired" || preview.status === "revoked") {
    const copy = preview.status === "expired"
      ? { title: t.expiredTitle, body: t.expiredBody }
      : { title: t.revokedTitle, body: t.revokedBody };
    return (
      <div className="flex flex-col gap-4">
        <Card>
          <CardHeader>
            <CardTitle>
              <h1>{copy.title}</h1>
            </CardTitle>
          </CardHeader>
          <CardContent className="flex flex-col gap-2 text-sm text-ink-muted">
            <p className="break-words">{copy.body}</p>
            <p className="break-words">
              {interpolate(t.contactHint, { organisation: preview.organisation_name })}
            </p>
          </CardContent>
        </Card>
      </div>
    );
  }

  const isUsed = preview.status === "used";
  const signedIn = props.hasSession && !sessionBroken && step === "form";
  const showConsent = !isUsed && step === "form";
  const enteringCode = step === "code";
  const codeRejected = message?.kind === "code-rejected";
  const consentMissing = message?.kind === "consent-required";

  return (
    <div className="flex flex-col gap-6">
      <div className="flex flex-col gap-2">
        <h1 className="break-words text-display text-ink">{isUsed ? t.usedTitle : t.heading}</h1>
        <p className="break-words text-ink-muted">{isUsed ? t.usedBody : t.intro}</p>
      </div>

      <dl className="grid grid-cols-1 gap-2 text-sm">
        <div className="flex flex-col gap-1">
          <dt className="font-medium text-ink">{t.projectLabel}</dt>
          <dd className="break-words text-ink-muted">{preview.project_title}</dd>
        </div>
        <div className="flex flex-col gap-1">
          <dt className="font-medium text-ink">{t.organisationLabel}</dt>
          <dd className="break-words text-ink-muted">{preview.organisation_name}</dd>
        </div>
        <div className="flex flex-col gap-1">
          <dt className="font-medium text-ink">{t.sentToLabel}</dt>
          <dd className="break-words text-ink-muted">{preview.masked_email}</dd>
        </div>
      </dl>

      {enteringCode ? (
        <Card>
          <CardHeader>
            <CardTitle>
              <span role="status">{codeSent ? t.codeSentTitle : t.codeEntryTitle}</span>
            </CardTitle>
          </CardHeader>
          <CardContent className="flex flex-col gap-4">
            <p className="break-words text-sm text-ink-muted">
              {interpolate(codeSent ? t.codeSentBody : t.codeEntryBody, { maskedEmail: preview.masked_email })}
            </p>
            <form
              className="flex flex-col gap-3"
              onSubmit={(event) => {
                event.preventDefault();
                onVerify();
              }}
            >
              <div className="flex flex-col gap-2">
                <Label htmlFor="invite-code">{t.codeLabel}</Label>
                <Input
                  id="invite-code"
                  ref={codeRef}
                  type="text"
                  inputMode="numeric"
                  autoComplete="one-time-code"
                  pattern="[0-9]*"
                  spellCheck={false}
                  value={code}
                  aria-invalid={codeRejected ? "true" : undefined}
                  aria-describedby={`${CODE_HINT_ID}${codeRejected ? ` ${MESSAGE_ID}` : ""}`}
                  // No `maxLength`: the browser would cut a pasted "123 456"
                  // before the space is dropped, and lose the last digit.
                  onChange={(event) => setCode(event.target.value.replace(/[^0-9]/g, "").slice(0, 6))}
                  className="max-w-48"
                />
                <p id={CODE_HINT_ID} className="break-words text-sm text-ink-muted">
                  {interpolate(t.codeHint, { maskedEmail: preview.masked_email })}
                </p>
              </div>
              {messageAlert}
              <div className="flex flex-wrap items-center gap-3">
                <Button type="submit" disabled={busy || code.length !== 6} className="w-fit">
                  {t.verifyCode}
                </Button>
                <Button
                  type="button"
                  variant="outline"
                  className="w-fit"
                  disabled={busy || secondsLeft !== null}
                  onClick={() => {
                    if (inFlight.current) return;
                    inFlight.current = true;
                    void askForCode().finally(() => {
                      inFlight.current = false;
                    });
                  }}
                >
                  {secondsLeft !== null
                    ? interpolate(t.resendIn, { seconds: secondsLeft })
                    : t.resend}
                </Button>
              </div>
            </form>
          </CardContent>
        </Card>
      ) : (
        <div className="flex flex-col gap-4">
          {showConsent ? (
            <div className="flex flex-col gap-2">
              <div className="flex min-h-10 items-start gap-3">
                <input
                  id={CONSENT_ID}
                  ref={checkboxRef}
                  type="checkbox"
                  required
                  className="mt-1 size-4 accent-accent"
                  checked={consent}
                  aria-invalid={consentMissing ? "true" : undefined}
                  aria-describedby={consentMissing ? MESSAGE_ID : undefined}
                  onChange={(event) => {
                    setConsent(event.target.checked);
                    // Ticking the box answers the message that asked for it.
                    if (consentMissing) setMessage(null);
                  }}
                />
                <Label htmlFor={CONSENT_ID} className="min-h-6 break-words font-normal leading-snug">
                  {t.consentLabel}
                </Label>
              </div>
              <PrivacyNotice />
            </div>
          ) : null}
          {messageAlert}
          {signedIn && !isUsed ? (
            <Button type="button" className="w-fit" disabled={busy || !consent} onClick={onContinue}>
              {t.continueLabel}
            </Button>
          ) : (
            <Button type="button" className="w-fit" disabled={busy} onClick={onSignIn}>
              {t.sendCode}
            </Button>
          )}
        </div>
      )}
    </div>
  );

  /** Ask for the preview again, after a service state offered retry. */
  async function loadPreviewAgain(): Promise<void> {
    setLoad({ kind: "loading" });
    try {
      const again = await fetchInvitationPreview(props.token, options);
      setLoad({ kind: "loaded", preview: again });
    } catch (error) {
      setLoad(previewError(error));
    }
  }
}

/**
 * The screen as the page renders it, wired to the Next router: a
 * replacement, never a push, so the token's address does not stay in the
 * history under the project's.
 */
export function InvitationScreen(props: {
  token: string;
  hasSession: boolean;
  fetchImpl?: typeof globalThis.fetch;
}): React.ReactElement {
  const router = useRouter();
  return (
    <InvitationFlow
      // One screen per link: nothing ticked, typed or refused under one
      // invitation may carry over to the next one opened in the same tab.
      key={props.token}
      token={props.token}
      hasSession={props.hasSession}
      replace={(href) => router.replace(href)}
      fetchImpl={props.fetchImpl}
    />
  );
}

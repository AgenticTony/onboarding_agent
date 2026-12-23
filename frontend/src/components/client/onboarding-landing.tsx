/**
 * The onboarding landing (WO-10 AC-4): what a client sees after
 * acceptance, before anything is recorded or sent.
 *
 * A server-compatible presentational component — it holds no state and
 * sends nothing. The interview it invites the client to start is WO-15's;
 * the text option here is the visible door to it, and the page it will
 * open does not exist yet, so it renders as a control that goes nowhere
 * until that order builds behind it.
 */

import { getDictionary, interpolate } from "@/i18n";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import {
  estimateMinutes,
  formatDuration,
  FRAMEWORK_V1_ESSENTIAL_SLOTS,
} from "./estimate";

/** The ids the progress bar and the option are known by. */
const PROGRESS_ID = "landing-progress";

/**
 * Render the landing.
 *
 * @param props - `projectTitle` is the accepted project's title, the one
 *   value the page reads from the server.
 * @returns The landing: welcome, explanation, estimate, starting
 *   progress, the privacy and recording statement, and the text option.
 */
export function OnboardingLanding(props: { projectTitle: string }): React.ReactElement {
  const t = getDictionary("en").landing;
  const minutes = estimateMinutes(FRAMEWORK_V1_ESSENTIAL_SLOTS);
  const duration = formatDuration(minutes);
  return (
    <div className="flex flex-col gap-6">
      <div className="flex flex-col gap-2">
        <p className="text-sm font-medium text-accent">{t.welcomeTitle}</p>
        <h1 className="break-words text-display text-ink">{props.projectTitle}</h1>
      </div>

      <Card>
        <CardHeader>
          <CardTitle>{t.explanationTitle}</CardTitle>
          <CardDescription>
            {t.durationLabel}: {interpolate(t.durationTemplate, { duration })}
          </CardDescription>
        </CardHeader>
        <CardContent className="flex flex-col gap-4">
          <ol className="flex flex-col gap-2 text-sm text-ink-muted">
            {t.explanationSteps.map((step, index) => (
              <li key={index} className="break-words leading-relaxed">
                {step}
              </li>
            ))}
          </ol>

          <div className="flex flex-col gap-1">
            <p className="text-sm font-medium text-ink">{t.progressLabel}</p>
            <div
              role="progressbar"
              id={PROGRESS_ID}
              aria-label={t.progressLabel}
              aria-valuemin={0}
              aria-valuenow={0}
              aria-valuemax={FRAMEWORK_V1_ESSENTIAL_SLOTS}
              className="h-2 w-full overflow-hidden rounded-control bg-surface-muted"
            >
              <div className="h-full w-0 bg-accent" />
            </div>
            <p className="text-sm text-ink-muted">
              {interpolate(t.progressNothingCovered, {
                covered: 0,
                total: FRAMEWORK_V1_ESSENTIAL_SLOTS,
              })}
            </p>
          </div>
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>{t.recordingTitle}</CardTitle>
        </CardHeader>
        <CardContent className="flex flex-col gap-4">
          <ul className="flex flex-col gap-2 text-sm text-ink-muted">
            {t.recordingStatement.map((line, index) => (
              <li key={index} className="break-words leading-relaxed">
                {line}
              </li>
            ))}
          </ul>
          <Button type="button" className="w-fit">
            {t.textOption}
          </Button>
        </CardContent>
      </Card>
    </div>
  );
}

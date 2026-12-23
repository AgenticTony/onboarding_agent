/**
 * Copy for the onboarding landing (WO-10): what a client sees after
 * acceptance, before anything is recorded or sent.
 *
 * One dictionary file per screen or feature, composed by
 * `src/i18n/index.ts`, so two work orders never edit the same file.
 */
export const landing = {
  metaTitle: "Your project",
  welcomeTitle: "Welcome",
  explanationTitle: "What happens next",
  explanationSteps: [
    "You describe your project in your own words, by writing to an interview agent.",
    "The agent asks follow-up questions and keeps a record of what you confirm.",
    "When every essential topic is covered, the record becomes a requirements document you can review.",
  ],
  durationLabel: "Estimated time",
  durationTemplate: "About {duration}, based on the topics still to cover.",
  progressLabel: "Progress",
  progressNothingCovered: "{covered} of {total} essential topics covered — nothing yet.",
  recordingTitle: "Privacy and recording",
  recordingStatement: [
    "Your answers are kept as the record your requirements document is built from.",
    "Nothing is recorded or streamed until you write your first answer.",
    "Voice arrives later; when it does, rooms are not recorded unless a setting says so.",
  ],
  textOption: "Start the interview by text",
};

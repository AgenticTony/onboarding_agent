/**
 * The privacy notice, rendered as plain React (WO-10).
 *
 * The notice's text has one source — `legal/privacy-notice-v1.md` — and
 * this component renders the structured copy of it that lives in the
 * dictionary. No Markdown renderer exists in this project and none may be
 * added, so nothing here interprets markup: headings are heading
 * elements, paragraphs are paragraph elements, list items are list
 * items. The whole notice is a focusable, scrollable region so a small
 * screen can read it with a keyboard, and it is named for assistive
 * technology by its own heading.
 */

import { getDictionary, type Dictionary } from "@/i18n";

/** The id of the notice's own heading, for the region's name. */
const NOTICE_HEADING_ID = "privacy-notice-heading";

/** One block of the notice: a paragraph, or a list. */
type Block = Dictionary["privacyNotice"]["sections"][number]["blocks"][number];

/** Whether a block is a paragraph rather than a list. */
function isParagraph(block: Block): block is Extract<Block, { kind: "paragraph" }> {
  return block.kind === "paragraph";
}

/**
 * Render the whole privacy notice.
 *
 * @returns The notice as a focusable, named, scrollable region.
 */
export function PrivacyNotice(): React.ReactElement {
  const { invite, privacyNotice: notice } = getDictionary("en");
  return (
    <section
      data-privacy-notice
      tabIndex={0}
      aria-labelledby={NOTICE_HEADING_ID}
      className="max-h-96 overflow-y-auto rounded-card border border-line bg-surface-raised px-4 py-4"
    >
      <h2 id={NOTICE_HEADING_ID} className="text-heading text-ink">
        {invite.noticeTitle}
      </h2>
      <div className="mt-2 flex flex-col gap-4 text-sm text-ink-muted">
        {notice.sections.map((section) => (
          <div key={section.heading}>
            <h3 className="text-sm font-semibold text-ink">{section.heading}</h3>
            <div className="mt-1 flex flex-col gap-2">
              {section.blocks.map((block, index) =>
                isParagraph(block) ? (
                  <p key={index} className="break-words leading-relaxed">
                    {block.text}
                  </p>
                ) : (
                  <ul key={index} className="flex list-disc flex-col gap-1 pl-5">
                    {block.items.map((item, itemIndex) => (
                      <li key={itemIndex} className="break-words leading-relaxed">
                        {item}
                      </li>
                    ))}
                  </ul>
                ),
              )}
            </div>
          </div>
        ))}
      </div>
    </section>
  );
}

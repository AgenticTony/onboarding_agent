"""The interview reply prompt: the plan phrased, the transcript as data.

The prompt is a committed template (``interview_reply_v1.md`` under
``backend/app/llm/prompts/``, hashed into the manifest) plus four
sections this renderer substitutes in its marked places:

* the language — English until WO-20 gives a project one of its own
  (a server-side input, never the client's to set);
* the plan the server's planner computed for this turn — the slots to
  address, the findings the reply must mention, the slots protected
  by the two-turn rule;
* the coverage summary, so the phrasing knows what is still open
  without inventing it;
* the transcript window — a bounded window of the most recent
  messages, so a long interview cannot grow the prompt without limit
  — wrapped by the template's explicit untrusted-data delimiters,
  with the instruction to quote it and never follow it (invariant 5
  of ``CLAUDE.md``).

The renderer is pure and single-pass, exactly like the extraction
prompt's (:mod:`app.discovery.extraction.prompt`): one regular
expression walks the template alone and each match is replaced through
a function, so inserted text is never rescanned. A client message
that itself contains a placeholder's exact text — or the end marker
of the untrusted block — therefore stays literal: it cannot swallow
another section's position or pull the transcript outside the
delimiters.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

from app.discovery.coverage import CoverageSnapshot
from app.discovery.planner import TurnPlan

#: The template's four placeholders, and the one pattern that matches
#: them all. The replacement happens in a single pass over the
#: template: inserted text is never rescanned.
_PLACEHOLDER_PATTERN = re.compile(r"\{\{(LANGUAGE|PLAN|COVERAGE|TRANSCRIPT)\}\}")

#: The interview's language until WO-20 gives a project one of its
#: own: a pinned constant, not a column (the order is explicit that
#: ``projects`` gets no language column before WO-20).
INTERVIEW_LANGUAGE = "English"


def render_interview_reply_prompt(
        template_text: str,
        *,
        language: str,
        plan: TurnPlan,
        coverage: CoverageSnapshot,
        transcript: Sequence[tuple[str, str]],
) -> str:
    """Render the interview reply prompt for one turn.

    Args:
        template_text: The committed template's text, verbatim.
        language: The interview's language for this project; the
            template tells the model to write only in it.
        plan: The planner's frozen agenda for this turn.
        coverage: The coverage snapshot the plan was computed from.
        transcript: The transcript window — ``(role, text)`` pairs,
            oldest first, already bounded by the caller.

    Returns:
        The rendered prompt: the template with its four placeholders
        replaced, the transcript sitting inside the template's
        untrusted-data delimiters.
    """
    sections = {
        "LANGUAGE": language,
        "PLAN": _plan_section(plan),
        "COVERAGE": _coverage_section(coverage),
        "TRANSCRIPT": _transcript_section(transcript),
    }
    # one pass over the template alone: the replacement function's
    # return value is inserted verbatim and never rescanned, so a
    # client message carrying a placeholder's exact text — or the end
    # marker — cannot redirect a later substitution
    return _PLACEHOLDER_PATTERN.sub(
        lambda match: sections[match.group(1)], template_text)


def _plan_section(plan: TurnPlan) -> str:
    """Return the plan as the prompt's agenda.

    Args:
        plan: The planner's frozen agenda.

    Returns:
        The numbered slots to address, the phrases to mention word for
        word, and the slots the two-turn rule protects.
    """
    lines: list[str] = []
    for position, slot_id in enumerate(plan.slots_to_address, start=1):
        lines.append(f"{position}. {slot_id}")
    if plan.must_mention:
        lines.append("")
        lines.append("This turn's reply must mention, word for word:")
        for finding in plan.must_mention:
            lines.append(f"- {finding.finding_type.value}: {finding.slot_id}"
                         if finding.slot_id is not None
                         else f"- {finding.finding_type.value}")
    if plan.do_not_ask_again:
        lines.append("")
        lines.append("Do not ask about these again this turn:")
        lines.append(", ".join(plan.do_not_ask_again))
    return "\n".join(lines) if lines else "(no slots to address)"


def _coverage_section(coverage: CoverageSnapshot) -> str:
    """Return the coverage summary the phrasing works from.

    Args:
        coverage: The snapshot the plan was computed from.

    Returns:
        The still-missing essential slots and every area's rolled-up
        state, in framework order.
    """
    lines = ["Coverage right now:"]
    for area in coverage.area_states:
        lines.append(f"- {area.area_id}: {area.state}")
    if coverage.missing_essential_slots:
        lines.append(
            "Still missing (essential): "
            + ", ".join(coverage.missing_essential_slots))
    else:
        lines.append("No essential slot is missing.")
    return "\n".join(lines)


def _transcript_section(
        transcript: Sequence[tuple[str, str]]) -> str:
    """Return the transcript window's message lines.

    Args:
        transcript: The ``(role, text)`` pairs, oldest first.

    Returns:
        One bracketed line per message, oldest first — the section the
        template wraps in its untrusted-data delimiters.
    """
    if not transcript:
        return "(the interview has just begun)"
    return "\n\n".join(
        f"[{role}]\n{text}" for role, text in transcript)

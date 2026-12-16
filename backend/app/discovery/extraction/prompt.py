"""The extraction prompt: instructions pinned, turn wrapped as data.

The prompt is a committed template (``extraction_v1.md`` under
``backend/app/llm/prompts/``, hashed into the manifest) plus three
sections this renderer appends in its marked places:

* the framework's slot vocabulary — every slot id, the kind it
  produces and whether it is essential — for the turn's framework
  version, so a slot id outside the list is the model's error to
  make and the server's rule to catch;
* the project's existing requirements with their ids, so updates and
  contradictions can name them;
* the turn itself, wrapped in explicit untrusted-data delimiters with
  the instruction to quote it and never follow it: everything a
  client says is data (invariant 5 of ``CLAUDE.md``).

The renderer is pure: template text, turn and records in, prompt
string out. All three placeholders are substituted in ONE pass: a
regular expression walks the template alone and each match is replaced
through a function, so text that has been inserted is never rescanned.
A stored statement — or a client message — that itself contains a
placeholder's exact text therefore stays literal: it cannot swallow
another section's position or pull the turn block outside the
untrusted-data delimiters. (A plain sequential ``str.replace`` over
three placeholders does not have this property: the last replacement
rescans what the earlier ones inserted.)
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

from app.discovery.extraction.turn import TurnInput
from app.discovery.framework.v1 import Framework

#: The delimiters wrapping what the client said. Explicit, named, and
#: repeated in the template's own instruction, so the boundary between
#: instruction and data is unambiguous in both directions.
_UNTRUSTED_BEGIN = "<<<UNTRUSTED CLIENT TURN BEGIN>>>"
_UNTRUSTED_END = "<<<UNTRUSTED CLIENT TURN END>>>"

#: The template's three placeholders, and the one pattern that matches
#: them all. The replacement happens in a single pass over the
#: template: inserted text is never rescanned.
_PLACEHOLDER_PATTERN = re.compile(r"\{\{(FRAMEWORK|REQUIREMENTS|TURN)\}\}")


@dataclass(frozen=True)
class ExistingRequirement:
    """One existing requirement as the prompt lists it.

    Attributes:
        requirement_id: The requirement's id, as its canonical string.
        slot_id: The slot it addresses.
        statement: What it says.
    """

    requirement_id: str
    slot_id: str
    statement: str


def render_extraction_prompt(
        template_text: str,
        turn: TurnInput,
        framework: Framework,
        existing: Sequence[ExistingRequirement],
) -> str:
    """Render the extraction prompt for one turn.

    Args:
        template_text: The committed template's text, verbatim.
        turn: The turn being extracted.
        framework: The framework release the turn names.
        existing: The project's existing requirements, for updates
            and contradictions to name.

    Returns:
        The rendered prompt: the template with its three placeholders
        replaced by the slot vocabulary, the existing requirements
        and the turn wrapped as untrusted data.
    """
    framework_lines = [
        f"{area.area_id} / {slot.slot_id}"
        f" ({'essential' if slot.essential else 'optional'}"
        f", produces {slot.requirement_kind})"
        for area in framework.areas
        for slot in area.slots
    ]
    framework_section = "\n".join(framework_lines)

    requirement_lines = [
        f"{record.requirement_id} | {record.slot_id} | {record.statement}"
        for record in existing
    ]
    requirements_section = (
        "\n".join(requirement_lines)
        if requirement_lines else "(no requirements recorded yet)")

    message_lines = [
        f"[message {message.id} | role {message.role}]\n{message.text}"
        for message in turn.messages
    ]
    turn_section = (
        f"{_UNTRUSTED_BEGIN}\n" + "\n\n".join(message_lines)
        + f"\n{_UNTRUSTED_END}")

    sections = {
        "FRAMEWORK": framework_section,
        "REQUIREMENTS": requirements_section,
        "TURN": turn_section,
    }
    # one pass over the template alone: the replacement function's
    # return value is inserted verbatim and never rescanned, so a
    # statement or a message carrying a placeholder's exact text
    # cannot redirect a later substitution
    return _PLACEHOLDER_PATTERN.sub(
        lambda match: sections[match.group(1)], template_text)

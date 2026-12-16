"""The verbatim-quote rule: evidence is a substring of its source.

One function decides whether a quote the model returned is evidence at
all: :func:`locate_quote`. The rule, stated exactly (the whitespace
ruling the orchestrator pinned 2026-12-16):

* Whitespace normalised means: any run of whitespace characters in
  either string — spaces, tabs, line breaks — counts as one space.
  Everything else must match exactly, including case and punctuation.
* A quote matches when its normalised form is a substring of the
  normalised source, and is not empty. A quote that differs by one
  letter, by case or by punctuation never matches; a quote that
  differs only in whitespace always does.
* What is stored is the source's own text for the matched span, never
  the model's spacing, so a stored quote is a byte-exact substring of
  the message it cites and a later check needs no normalising
  (invariant 3 of ``CLAUDE.md``).

The span mapping works character by character: the normaliser records,
for every character of the normalised source, the index of the source
character it came from, so a match in normalised text maps back to a
contiguous span of the original. The span keeps the source's own
interior whitespace — its line breaks and its tabs — because the
boundaries land on the first and last non-whitespace-adjacent source
characters of the match.
"""

from __future__ import annotations


def _normalise_with_offsets(text: str) -> tuple[str, list[int]]:
    """Return *text* normalised, with each character's source index.

    Any run of whitespace becomes one space; leading and trailing
    whitespace vanish. Every character of the result carries the index
    of the source character it came from — for a collapsed run, the
    run's first whitespace character.

    Args:
        text: The source or quote text to normalise.

    Returns:
        The normalised text and, per character, its index into *text*.
    """
    characters: list[str] = []
    offsets: list[int] = []
    index = 0
    while index < len(text):
        character = text[index]
        if character.isspace():
            run_start = index
            while index < len(text) and text[index].isspace():
                index += 1
            # an interior run becomes one space carrying the run's
            # first character's offset; a leading or trailing run
            # vanishes (nothing has been appended yet, or nothing
            # follows, so "interior" is decided by content on both
            # sides)
            if characters and index < len(text):
                characters.append(" ")
                offsets.append(run_start)
        else:
            characters.append(character)
            offsets.append(index)
            index += 1
    return "".join(characters), offsets


def locate_quote(quote: str, source: str) -> str | None:
    """Locate one quote inside its source, whitespace normalised.

    Args:
        quote: The quote the model returned.
        source: The message text the quote cites.

    Returns:
        The span of *source* whose normalised form the normalised
        quote equals — the message's own text, to store as evidence —
        or ``None`` when the quote is not evidence: it normalises to
        nothing, or its normalised form is not a substring of the
        normalised source.
    """
    normalised_quote, _ = _normalise_with_offsets(quote)
    if not normalised_quote:
        return None
    normalised_source, offsets = _normalise_with_offsets(source)
    at = normalised_source.find(normalised_quote)
    if at < 0:
        return None
    start = offsets[at]
    end = offsets[at + len(normalised_quote) - 1] + 1
    return source[start:end]

"""The slug rule for organisations (WO-06 AC-1).

One function derives a slug from a name and one makes it unique; the
bootstrap command and nothing else calls them. The slug is lowercase
ASCII with runs of anything else folded to single hyphens, never
empty, and never longer than the ``organisations.slug`` column
(``String(120)``, unique).

Swedish names transliterate, not vanish: the interface ships in
Swedish (ADR-015), so ``Öresund Analys AB`` becomes
``oresund-analys-ab`` — each character is decomposed (NFKD) and its
combining mark dropped, and the few letters with no decomposable form
(``ß``, ``æ``, ``ø`` and the other Nordic ones) carry a small explicit
map. A name with no Latin content at all still yields ``org``: the
slug is never empty, because the column is ``NOT NULL`` and unique and
a collision on emptiness would be a silent cross-name dependency
between organisations.

Uniqueness is served by a short random suffix on the derived base —
but the suffix only helps once the base is taken: two concurrent
bootstraps of one fresh name derive the same first candidate, and the
unique constraint, not this function, is the arbiter — the caller
catches that conflict and retries with a fresh suffix.
"""

from __future__ import annotations

import re
import secrets
import unicodedata
from collections.abc import Collection

#: The column length the slug must respect (``String(120)``).
SLUG_MAX_LENGTH = 120

# The letters Unicode composition cannot take apart, mapped by hand.
# Everything else Latin transliterates through NFKD decomposition.
_TRANSLITERATIONS = str.maketrans({
    "ß": "ss", "æ": "ae", "ø": "oe", "œ": "oe", "đ": "d", "ł": "l",
    "þ": "th", "ð": "d", "ħ": "h", "ŧ": "t",
})

# Anything that is not a lowercase ASCII alphanumeric character, and
# every run of such characters, becomes one hyphen.
_NON_SLUG_RUN = re.compile(r"[^a-z0-9]+")

# The random suffix: six hex characters from three bytes of entropy.
_SUFFIX_BYTES = 3


def slugify(name: str) -> str:
    """Derive the base slug of an organisation *name*.

    Args:
        name: The organisation name as given on the command line.

    Returns:
        The name transliterated and folded to lowercase ASCII words
        joined by single hyphens, stripped of leading and trailing
        hyphens — again after truncation, so a cap never leaves a
        dangling one — and capped at the column length. A name with no
        Latin content at all still yields ``org``; a slug is never
        empty.
    """
    decomposed = unicodedata.normalize(
        "NFKD", name.lower().translate(_TRANSLITERATIONS))
    without_marks = "".join(
        character for character in decomposed
        if not unicodedata.combining(character))
    slug = _NON_SLUG_RUN.sub("-", without_marks).strip("-")
    return (slug or "org")[:SLUG_MAX_LENGTH].rstrip("-") or "org"


def unique_slug(taken: Collection[str], base: str) -> str:
    """Return a slug derived from *base* that is not in *taken*.

    The base itself when it is free; otherwise the base, shortened to
    leave room, with a short random hyphenated suffix. The suffix
    makes two runs of the same name pick different candidates; it
    cannot make the first candidate unique against a concurrent run
    that reads the same free base — the insert's unique constraint
    decides that race, and the caller retries with this function.

    Args:
        taken: Every slug that already exists, however the caller
            collected them.
        base: The derived base slug (:func:`slugify`'s output).

    Returns:
        A slug of at most the column length that is not in *taken*.
    """
    candidate = base[:SLUG_MAX_LENGTH]
    while candidate in taken:
        suffix = secrets.token_hex(_SUFFIX_BYTES)
        room = SLUG_MAX_LENGTH - len(suffix) - 1
        candidate = f"{base[:room].rstrip('-')}-{suffix}"
    return candidate

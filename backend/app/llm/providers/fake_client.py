"""The scripted provider: deterministic, honest, for tests (WO-12).

The fake implements the same protocol as the real client but answers
from a script the test sets, purpose by purpose. It is the default
provider when ``PORTAL_ENV=test`` and is refused in production by the
registry before any call is made.

Honesty rules, so a test can never pass on a made-up reply:

* asking it for a purpose with no script raises
  :class:`UnscriptedPurposeError` — there is no default answer;
* a script for one purpose never answers a call made for another — the
  scripted result's own purpose must match the call's;
* a script may also be an exception instance, raised as-is, so a test
  can rehearse any typed failure.

It performs no I/O, holds no credential and logs nothing: the fake
exists to keep the suite hermetic, and a call that reached the network
because of it would be a defect in the rig, not a script's behaviour.
"""

from __future__ import annotations

import collections.abc
from collections.abc import Mapping

from app.llm.client import LLMResult
from app.llm.purposes import Purpose, UnknownPurposeError


class UnscriptedPurposeError(RuntimeError):
    """The fake was asked for a purpose it holds no script for."""

    def __init__(self, purpose: object) -> None:
        """Refuse the call, naming the purpose.

        Args:
            purpose: The purpose that had no script; a registry value,
                never personal data.
        """
        super().__init__(f"no script for purpose: {purpose!r}")


class FakeLLMClient:
    """A scripted ``LLMClient``: answers by purpose, or refuses."""

    def __init__(
        self,
        scripts: Mapping[Purpose, LLMResult | Exception] | None = None,
    ) -> None:
        """Start with the scripts given, or with none at all.

        Args:
            scripts: The initial per-purpose scripts; a test usually
                sets them one by one with :meth:`script` instead.
        """
        self._scripts: dict[Purpose, LLMResult | Exception] = dict(scripts or {})

    def script(self, purpose: Purpose, outcome: LLMResult | Exception) -> None:
        """Set the script for *purpose*.

        Args:
            purpose: The purpose this script answers.
            outcome: The result to return, or the exception to raise,
                when *purpose* is asked for.
        """
        self._scripts[purpose] = outcome

    def complete(self, purpose: Purpose, rendered_input: str) -> LLMResult:
        """Answer from the script, or refuse — never invent a reply.

        A purpose given as its snake_case id is coerced exactly as the
        real client coerces it, so both implementations accept the same
        callers.

        Args:
            purpose: The purpose the call names, or its snake_case id.
            rendered_input: The rendered prompt text; ignored — the
                fake answers from its script, not from the input.

        Returns:
            The scripted result.

        Raises:
            UnknownPurposeError: The value matches no purpose at all —
                the same refusal the real client makes, before anything
                else.
            UnscriptedPurposeError: No script exists for *purpose*, the
                scripted result belongs to a different purpose, or the
                script is itself such an error.
        """
        if not isinstance(purpose, Purpose):
            try:
                purpose = Purpose(purpose)
            except ValueError:
                raise UnknownPurposeError(purpose) from None
        if purpose not in self._scripts:
            raise UnscriptedPurposeError(purpose)
        outcome = self._scripts[purpose]
        if isinstance(outcome, Exception):
            raise outcome
        if outcome.purpose != purpose:
            raise UnscriptedPurposeError(
                f"script for {outcome.purpose!r} cannot answer {purpose!r}")
        return outcome

    def stream(
            self, purpose: Purpose, rendered_input: str, *,
            on_text: collections.abc.Callable[[str], None],
    ) -> LLMResult:
        """Answer from the script, streaming the scripted text.

        The scripted result's text is handed over in three pieces —
        enough for a caller's per-token handling to run, without
        inventing timing the script never asked for. Everything else
        is :meth:`complete`'s behaviour verbatim: the script decides,
        an unscripted purpose refuses, and nothing is invented.

        Args:
            purpose: The purpose the call names, or its snake_case id.
            rendered_input: The rendered prompt text; ignored.
            on_text: Called with each piece of the scripted reply; a
                scripted failure yields nothing.

        Returns:
            The scripted result, whole.

        Raises:
            The same errors :meth:`complete` raises, raised before any
            piece is handed over.
        """
        result = self.complete(purpose, rendered_input)
        text = result.text or ""
        third = max(1, len(text) // 3)
        for start in range(0, len(text), third):
            on_text(text[start:start + third])
        return result

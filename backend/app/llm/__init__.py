"""The one door every model call goes through (WO-12).

A client describes a project, the interview engine renders a prompt, and
this package is the only code that talks to a language model: one
protocol (:mod:`app.llm.client`), one closed table of purposes with
their pins (:mod:`app.llm.purposes`), one registry resolved from
settings (:mod:`app.llm.registry`) and one implementation per provider
under :mod:`app.llm.providers`. Nothing outside this package constructs
a provider client, and nothing inside it stores what a client said —
the ledger that records calls is Slice S2.

Nothing about a client is kept beyond identifiers: prompts and responses
pass through as values, never reach a log line, and the recorded facts
of a call are its purpose, model, outcome, token counts, latency and
where inference ran.
"""

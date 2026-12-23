"""The document domain: validation, scanning port, upload flow (WO-16).

Three modules, one boundary. ``validation`` decides whether a name
and a content type may enter at all — everything it refuses is
client input, and nothing it raises ever echoes that input.
``scanning`` is the port WO-17's engines plug into: a verdict type,
a scanner protocol, and a default that answers ``unknown`` because
an unscanned document must stay in quarantine, never guess.
``upload`` carries a request's bytes to quarantine storage while
they stream, holding only what the proofs need (the honest bound
AC-1 asks to be stated, not hidden).
"""

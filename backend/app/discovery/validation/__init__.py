"""The validation package: source-checked rules for untrusted answers.

Everything the model returns is checked here, against the source it
claims to quote, before anything is stored (WO-13 S2; ARCHITECTURE.md
§5). The package is pure: it imports nothing from the database, the
web layer or any provider — the handler passes it the turn and the
project's records, and it returns verdicts.
"""

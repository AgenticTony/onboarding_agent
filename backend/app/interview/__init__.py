"""The interview package: the session, the turn, the streamed reply (WO-14).

``app.interview.turns`` is the module the extraction handler's seam
imports at run time (``app.jobs.handlers.extract_turn`` names it), so
the package's import side stays minimal: the models live in
``app.models.interview`` and the routes in ``app.api.v1.sessions``.
"""

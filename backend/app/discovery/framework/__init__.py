"""The released discovery frameworks, one immutable module per version.

A released version is immutable: a change is a new version, and every
coverage snapshot names the version it was computed with
(``ARCHITECTURE.md`` §5). ``v1`` is the first release.
"""

from __future__ import annotations

from app.discovery.framework import v1

__all__ = ["v1"]

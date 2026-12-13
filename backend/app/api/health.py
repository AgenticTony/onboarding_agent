"""The health route."""

from __future__ import annotations

from fastapi import APIRouter

router = APIRouter()


@router.get("/health")
async def health() -> dict[str, str]:
    """Answer that the service is up.

    Returns:
        ``{"status": "ok"}`` — no database, no dependency, no environment.
    """
    return {"status": "ok"}

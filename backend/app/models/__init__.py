"""Every ORM model, imported so one metadata sees every table.

Alembic's ``target_metadata`` is ``Base.metadata``; a model module that
is not imported here does not exist as far as the migrations are
concerned. Later orders add their model modules here, one import line
each.
"""

from __future__ import annotations

from app.models.ai_calls import AICall
from app.models.base import Base, TenantBase, TimestampMixin, utcnow
from app.models.consents import Consent
from app.models.documents import Document
from app.models.findings import Finding, FindingRequirement
from app.models.interview import DiscoverySession, Message
from app.models.invitations import Invitation
from app.models.jobs import Job
from app.models.ratelimit import RateLimitBucket
from app.models.requirements import (
    OpenQuestion,
    Requirement,
    RequirementEvidence,
)
from app.models.tenants import (
    AuditEvent,
    Client,
    Organisation,
    OrgMember,
    Project,
    ProjectMember,
)

__all__ = [
    "AICall",
    "AuditEvent",
    "Base",
    "Client",
    "Consent",
    "DiscoverySession",
    "Document",
    "Finding",
    "FindingRequirement",
    "Invitation",
    "Job",
    "Message",
    "OpenQuestion",
    "OrgMember",
    "Organisation",
    "Project",
    "ProjectMember",
    "RateLimitBucket",
    "Requirement",
    "RequirementEvidence",
    "TenantBase",
    "TimestampMixin",
    "utcnow",
]

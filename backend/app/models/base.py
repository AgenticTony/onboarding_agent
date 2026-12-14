"""The declarative base and the tenant base every tenant table inherits.

One ``Base`` owns the metadata — Alembic's ``target_metadata`` — and the
deterministic ``naming_convention`` gives every constraint a stable name
on both SQLite and Postgres, so a downgrade never fails on an unnamed
constraint and both legs render the same DDL.

``TenantBase`` carries the tenancy column: a non-null, indexed
``organisation_id`` foreign key to ``organisations.id`` (ARCHITECTURE.md
§4). Every tenant-owned table inherits it. ``organisations`` itself is
the tenant root — its primary key *is* the organisation identifier — so
it inherits ``Base`` directly and no table carries a redundant
self-reference. ``alembic_version`` is Alembic's own bookkeeping, not
application data, and never appears in this metadata.
"""

from __future__ import annotations

import datetime
import uuid
from typing import Any, ClassVar

from sqlalchemy import DateTime, Dialect, ForeignKey, MetaData, Uuid
from sqlalchemy.orm import DeclarativeBase, Mapped, declared_attr, mapped_column
from sqlalchemy.types import TypeDecorator, TypeEngine

# Deterministic constraint names on both dialects (SQLAlchemy's
# documented convention set): every Alembic-generated DDL statement names
# what it creates and drops. Unique constraints and foreign keys name
# every column they cover (%(column_0_N_name)s), so two constraints
# starting with the same column can never collide on one name.
NAMING_CONVENTION: dict[str, str] = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_N_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


def utcnow() -> datetime.datetime:
    """Return the current UTC time, timezone-aware.

    The Python-side default for the timestamp columns: portable across
    SQLite and Postgres, unlike a server-side ``now()`` whose SQLite
    rendering is naive.

    Returns:
        The current moment as an aware UTC datetime.
    """
    return datetime.datetime.now(datetime.UTC)


class UTCDateTime(TypeDecorator[datetime.datetime]):
    """A timezone-aware UTC datetime on every dialect.

    SQLite renders ``DateTime`` as a naive timestamp: without this
    wrapper a row written with an aware datetime reads back naive, and
    the first comparison against :func:`utcnow` raises. Binding
    normalises aware values to UTC and refuses naive ones; reading
    attaches UTC to a naive result. The DDL is the parent
    ``DateTime(timezone=True)`` on both dialects.
    """

    cache_ok = True
    impl = DateTime(timezone=True)

    def process_bind_param(
        self, value: datetime.datetime | None, dialect: Dialect
    ) -> datetime.datetime | None:
        """Normalise an aware datetime to UTC; refuse a naive one.

        Args:
            value: The datetime about to be stored, or ``None``.
            dialect: The dialect in use.

        Returns:
            The value in UTC, or ``None`` unchanged.

        Raises:
            ValueError: When *value* carries no timezone: a naive
                datetime is ambiguous, and the ambiguity is exactly what
                this type exists to remove.
        """
        if value is None:
            return None
        if value.tzinfo is None:
            raise ValueError(
                f"naive datetime refused for a UTCDateTime column: {value!r};"
                " use models.base.utcnow()"
            )
        return value.astimezone(datetime.UTC)

    def process_result_value(
        self, value: datetime.datetime | None, dialect: Dialect
    ) -> datetime.datetime | None:
        """Attach UTC to a naive result; leave aware values unchanged.

        Args:
            value: The datetime read from the database, or ``None``.
            dialect: The dialect in use.

        Returns:
            An aware datetime in UTC, or ``None`` unchanged.
        """
        if value is None or value.tzinfo is not None:
            return value
        return value.replace(tzinfo=datetime.UTC)


class Base(DeclarativeBase):
    """The one declarative base: deterministic names, portable types.

    The ``type_annotation_map`` makes ``Mapped[uuid.UUID]`` a
    ``Uuid(as_uuid=True)`` column (native UUID on Postgres, CHAR(32) on
    SQLite) and every ``Mapped[datetime.datetime]`` a :class:`UTCDateTime`
    — aware on the way in, aware on the way out, on both legs.
    """

    metadata = MetaData(naming_convention=NAMING_CONVENTION)

    # A class-level lookup table, never an instance field.
    type_annotation_map: ClassVar[
        dict[type[Any], TypeEngine[Any]]
    ] = {
        uuid.UUID: Uuid(as_uuid=True),
        datetime.datetime: UTCDateTime(),
    }


class TimestampMixin:
    """``created_at`` and ``updated_at``, aware UTC, ORM-maintained."""

    created_at: Mapped[datetime.datetime] = mapped_column(
        default=utcnow, nullable=False)
    updated_at: Mapped[datetime.datetime] = mapped_column(
        default=utcnow, onupdate=utcnow, nullable=False)


class TenantBase(Base):
    """The abstract base every tenant-owned table inherits.

    Subclasses get the tenancy column: ``organisation_id``, non-null,
    indexed, referencing ``organisations.id``. Rows without an
    organisation do not exist, and a missing ``WHERE organisation_id``
    is compensated for by row-level security, not by trust.
    """

    __abstract__ = True

    @declared_attr.directive
    def organisation_id(cls) -> Mapped[uuid.UUID]:
        """The organisation this row belongs to: never null, always indexed.

        Returns:
            The mapped tenancy column, one copy per subclass table.
        """
        return mapped_column(
            ForeignKey("organisations.id"), nullable=False, index=True
        )

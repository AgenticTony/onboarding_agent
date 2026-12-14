"""The discovery engine: what must be asked, what has been answered.

This package is the part of the requirements engine that holds no model
and no database (``ARCHITECTURE.md`` §5): the released discovery
frameworks, the requirement status transition table, and the coverage
computation. Completion is a fact computed here, not a feeling a model
reports, so the package imports nothing from SQLAlchemy, Alembic, the
application's database core, the ORM models, any web framework or any
model provider — a purity the contract tests prove over the syntax
trees of every module.
"""

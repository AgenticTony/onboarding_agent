"""Typed settings: the one reader of the process environment.

Every setting the application owns is a field of one ``Settings`` class with
the prefix ``PORTAL_``. A key that matches no setting is refused from the
environment file and from the constructor, naming the key.

pydantic-settings ignores a misspelled variable in the process environment
even with the prefix set and ``extra="forbid"`` — checked against its
documentation on 2026-12-13 — so this module adds the boot guard
``check_environment``: any ``PORTAL_*`` variable that matches no setting
stops boot, naming the variable and the nearest setting. This is the only
module that reads ``os.environ``; a source-level test in the suite proves
that nothing else does.

Variables owned by other tools keep their names — ``ANTHROPIC_API_KEY``,
``SENTRY_DSN``, ``RENDER_GIT_BRANCH``, ``NEXT_TELEMETRY_DISABLED`` — and the
application never defines them under its own prefix.

Required values are validated when ``PORTAL_ENV`` is ``production``:
``REQUIRED_IN_PRODUCTION`` names the settings that must not be ``None``.
None is required yet: the database setting exists (WO-04 S1) but nothing
connects to it until the session factories of S2 make it required, and
authentication is WO-05's. The mechanism exists and is tested on a
settings subclass, so a later order adds only a field and a name.
"""

from __future__ import annotations

import difflib
import os
from collections.abc import Mapping
from functools import lru_cache
from typing import ClassVar, Literal

from pydantic_settings import BaseSettings, SettingsConfigDict

ENV_PREFIX = "PORTAL_"


class SettingsError(RuntimeError):
    """Raised when boot refuses the environment or the settings."""


class Settings(BaseSettings):
    """The one settings class the application owns.

    Fields are set only through ``PORTAL_``-prefixed variables, a matching
    environment file, or the constructor. Unknown keys are refused, never
    silently ignored.
    """

    model_config = SettingsConfigDict(
        env_prefix="PORTAL_", env_file=".env", extra="forbid"
    )

    # Fails closed (ADR-030): an unset environment is a production boot —
    # dev and test are opted in explicitly, never defaulted into.
    env: Literal["dev", "test", "production"] = "production"
    debug: bool = False
    test_database_url: str | None = None
    # The application database. WO-04 S1 adds the setting and the models;
    # nothing connects to it yet, so it is not required in production
    # until the session factories arrive in S2.
    database_url: str | None = None

    # Names of settings that must not be None when PORTAL_ENV=production.
    # None yet in this order; later orders add names here.
    REQUIRED_IN_PRODUCTION: ClassVar[frozenset[str]] = frozenset()

    @classmethod
    def setting_names(cls) -> frozenset[str]:
        """Return every setting name as the environment spells it.

        Returns:
            The prefixed, upper-cased name of every field, matching the
            case-insensitive way pydantic-settings reads variables.
        """
        return frozenset(
            f"{ENV_PREFIX}{name}".upper() for name in cls.model_fields
        )


def check_environment(
    environ: Mapping[str, str] | None = None,
    settings_class: type[Settings] = Settings,
) -> None:
    """Refuse any ``PORTAL_*`` variable that matches no setting.

    The guard pydantic-settings cannot give: it ignores misspelled
    variables in the process environment, so boot checks them itself.

    Args:
        environ: The environment to check; the process environment when
            ``None``.
        settings_class: The settings class whose names are allowed; the
            application's own unless a test passes a subclass.

    Raises:
        SettingsError: Naming the variable and the nearest setting.
    """
    source: Mapping[str, str] = os.environ if environ is None else environ
    names = settings_class.setting_names()
    prefix = ENV_PREFIX.upper()
    for variable in sorted(source):
        upper = variable.upper()
        if not upper.startswith(prefix) or upper in names:
            continue
        nearest = difflib.get_close_matches(upper, sorted(names), n=1, cutoff=0.3)
        hint = f"; nearest setting is {nearest[0]}" if nearest else ""
        raise SettingsError(
            f"unknown {ENV_PREFIX} variable {variable}: it matches no setting"
            f"{hint}"
        )


def validate_required_for_production(settings: Settings) -> None:
    """Refuse a production boot when a required setting is unset.

    Args:
        settings: The loaded settings.

    Raises:
        SettingsError: When ``env`` is ``production`` and a setting named in
            ``REQUIRED_IN_PRODUCTION`` is ``None``, naming each missing one.
    """
    if settings.env != "production":
        return
    missing = sorted(
        name
        for name in settings.REQUIRED_IN_PRODUCTION
        if getattr(settings, name) is None
    )
    if missing:
        raise SettingsError(
            f"settings required in production are unset: {', '.join(missing)}"
        )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Load the settings once, validating them for the environment.

    Every process that loads settings is guarded here — the application,
    workers, CLIs — not only the factory: the environment is refused
    before anything is instantiated.

    Returns:
        The one settings instance for this process.

    Raises:
        SettingsError: When the environment carries an unknown
            ``PORTAL_*`` variable, or a value required in production is
            unset.
    """
    check_environment()
    settings = Settings()
    validate_required_for_production(settings)
    return settings

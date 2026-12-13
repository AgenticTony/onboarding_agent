"""Judge the dependency lock files.

The three dependency files are a contract:

* ``requirements.txt`` — the direct dependencies, as ranges. pytest and
  ruff are development tools and do not belong in it.
* ``requirements.lock`` — the production pins: ``pip freeze`` of a clean
  Python 3.12 virtual environment after
  ``pip install -r requirements.txt``.
* ``requirements.dev.lock`` — the development pins: ``pip freeze`` of a
  clean Python 3.12 virtual environment after
  ``pip install -r requirements.txt pytest ruff``.

Locks are generated, never typed. To regenerate one, create a fresh
``python3.12 -m venv``, install as above and write the freeze output to the
file (plain ``pip freeze``: it skips ``pip`` itself on Python 3.12; never
``--all``, which would pin pip).

This script is the judge. It fails when:

* a lock line is not ``name==version``;
* the dev lock is not a version-identical superset of the production lock;
* pytest or ruff is pinned in the production lock, or missing from the dev
  lock, or listed as a direct requirement;
* a bootstrap tool (pip, setuptools, wheel) is pinned in either lock;
* a direct dependency in requirements.txt is missing from a lock;
* a line in requirements.txt has no version range.

Standard library only. Run from anywhere, optionally against a mutated
copy of the three files (the contract tests do exactly that):

    python3 backend/scripts/check_dev_lock.py [BACKEND_DIR]

Exit status 0 when the locks agree, 1 otherwise, with one stderr line per
difference, each naming what is wrong.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]

DEV_TOOLS = ("pytest", "ruff")
BOOTSTRAP_TOOLS = ("pip", "setuptools", "wheel")

_PIN_LINE = re.compile(
    r"^(?P<name>[A-Za-z0-9][A-Za-z0-9._-]*)=="
    r"(?P<version>[0-9][0-9A-Za-z.+\-_]*)$"
)
_REQUIREMENT_LINE = re.compile(
    r"^(?P<name>[A-Za-z0-9][A-Za-z0-9._-]*)\s*(?P<spec>[<>=!~].*)$"
)
_SPECIFIER = re.compile(
    r"^(?:===|==|>=|<=|!=|~=|>|<)?[0-9][0-9A-Za-z.*+]*"
    r"(?:\s*,\s*(?:===|==|>=|<=|!=|~=|>|<)?[0-9][0-9A-Za-z.*+]*)*$"
)


def normalize(name: str) -> str:
    """Return the canonical comparison form of a distribution name.

    Args:
        name: The name as a file spells it.

    Returns:
        The name lower-cased, with runs of ``-``, ``_`` and ``.`` as one
        ``-``, the way the packaging standard compares names.
    """
    return re.sub(r"[-_.]+", "-", name).lower()


def parse_lock_file(path: Path, problems: list[str]) -> dict[str, str]:
    """Parse one lock file into name→version, reporting bad lines.

    Args:
        path: The lock file to parse.
        problems: The list to append violations to, naming each bad line.

    Returns:
        The normalised name of every pin mapped to its version.
    """
    pins: dict[str, str] = {}
    content = path.read_text(encoding="utf-8").splitlines()
    for number, line in enumerate(content, start=1):
        text = line.strip()
        if not text or text.startswith("#"):
            continue
        match = _PIN_LINE.match(text)
        if match is None:
            problems.append(
                f"{path.name}:{number}: not a name==version pin: {text}")
            continue
        pins[normalize(match.group("name"))] = match.group("version")
    return pins


def parse_requirements(path: Path, problems: list[str]) -> dict[str, str]:
    """Parse the direct requirements into name→spec, reporting bad lines.

    Args:
        path: The requirements file to parse.
        problems: The list to append violations to, naming each bad line.

    Returns:
        The normalised name of every entry mapped to its version range.
    """
    entries: dict[str, str] = {}
    content = path.read_text(encoding="utf-8").splitlines()
    for number, line in enumerate(content, start=1):
        text = line.split("#", 1)[0].strip()
        if not text:
            continue
        match = _REQUIREMENT_LINE.match(text)
        if match is None or not _SPECIFIER.match(match.group("spec")):
            problems.append(
                f"{path.name}:{number}: not a name plus version range: {text}")
            continue
        entries[normalize(match.group("name"))] = match.group("spec")
    return entries


def check_dependencies(backend_dir: Path) -> list[str]:
    """Judge the three dependency files against the contract.

    Args:
        backend_dir: The directory holding ``requirements.txt``,
            ``requirements.lock`` and ``requirements.dev.lock``.

    Returns:
        Every violation, one per line, each naming what is wrong.
    """
    problems: list[str] = []
    requirements_path = backend_dir / "requirements.txt"
    production_path = backend_dir / "requirements.lock"
    development_path = backend_dir / "requirements.dev.lock"

    for path in (requirements_path, production_path, development_path):
        if not path.is_file():
            problems.append(f"missing file: {path}")
    if problems:
        return problems

    entries = parse_requirements(requirements_path, problems)
    production = parse_lock_file(production_path, problems)
    development = parse_lock_file(development_path, problems)

    for tool in DEV_TOOLS:
        if tool in entries:
            problems.append(
                f"{requirements_path.name}: {tool} is a development tool"
                " and does not belong in the direct requirements")
        if tool in production:
            problems.append(
                f"{production_path.name}: the development tool {tool}"
                " is pinned in the production lock")
        if tool not in development:
            problems.append(
                f"{development_path.name}: {tool} is missing from the"
                " development lock")

    locks = ((production_path.name, production),
             (development_path.name, development))
    for lock_name, pins in locks:
        for tool in BOOTSTRAP_TOOLS:
            if tool in pins:
                problems.append(
                    f"{lock_name}: the bootstrap tool {tool} must stay out"
                    " of the lock")

    for name in sorted(entries):
        if name not in production:
            problems.append(
                f"{requirements_path.name}: {name} is missing from"
                f" {production_path.name}")
        if name not in development:
            problems.append(
                f"{requirements_path.name}: {name} is missing from"
                f" {development_path.name}")

    for name in sorted(production):
        version = production[name]
        dev_version = development.get(name)
        if dev_version is None:
            problems.append(
                f"{development_path.name}: {name}=={version} is missing"
                " from the development lock")
        elif dev_version != version:
            problems.append(
                f"{development_path.name}: {name}=={version}"
                f" (production) is pinned as {name}=={dev_version} here")

    return problems


def main() -> int:
    """Run the check.

    Returns:
        The process exit status: 0 when the locks agree, 1 otherwise.
    """
    parser = argparse.ArgumentParser(
        description="Judge requirements.txt and the two lock files.")
    parser.add_argument(
        "backend_dir",
        nargs="?",
        type=Path,
        default=BACKEND_DIR,
        help="directory holding the three requirements files"
             " (default: this repository's backend/)",
    )
    args = parser.parse_args()

    problems = check_dependencies(args.backend_dir)
    if problems:
        print(f"{len(problems)} problem(s) with the dependency files:",
              file=sys.stderr)
        for problem in problems:
            print(f"  - {problem}", file=sys.stderr)
        return 1
    print("OK: requirements.txt, requirements.lock and"
          " requirements.dev.lock agree")
    return 0


if __name__ == "__main__":
    sys.exit(main())

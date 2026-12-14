#!/usr/bin/env python3
"""Write the prompt-template manifest: every template, hashed and sorted.

The one script that writes ``backend/app/llm/prompts/manifest.json``
(WO-12 AC-4). A prompt is code: it is reviewed like code and pinned
like code. This script hashes every ``.md`` template file under the
prompts directory and writes the manifest in a stable, sorted order,
so the diff of a prompt change is the diff of its hash and nothing
else — and the protected pin test (``backend/tests/test_llm_prompt_pins.py``)
fails until this script has been run.

Standard library only, by design: it judges files, exactly as
``check_dev_lock.py`` does, and it never imports the application.

The manifest's shape, stable by contract:

``{"templates": {"<file name>": {"sha256": ..., "version": ...}}}``

* the file name, not a path: every template sits directly in the
  prompts directory;
* ``sha256`` over the file's bytes;
* ``version`` parsed from the filename's ``_vN`` suffix — the fact a
  ledger row's ``prompt_version`` cites, which is why a template with
  no version suffix is refused rather than recorded versionless.

Usage::

    python3 scripts/update_prompt_manifest.py            # the real
                                                          # prompts dir
    python3 scripts/update_prompt_manifest.py --dir PATH # a copy

Exit status: 0 when the manifest was written, 1 when a template has no
``_vN`` version suffix (naming the file) — recording it versionless
would make the ledger's prompt version ambiguous, so the script stops
and the manifest is left untouched.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
DEFAULT_PROMPTS_DIR = BACKEND / "app" / "llm" / "prompts"
MANIFEST_NAME = "manifest.json"
TEMPLATE_SUFFIX = ".md"

# The version suffix a template's filename must end its stem with.
_VERSION_PATTERN = re.compile(r"_v(?P<version>\d+)$")


def template_version(name: str) -> str:
    """Return the version a template's filename carries.

    Args:
        name: The template's file name.

    Returns:
        The ``vN`` string parsed from the name's stem.

    Raises:
        ValueError: When the name carries no ``_vN`` suffix.
    """
    match = _VERSION_PATTERN.search(Path(name).stem)
    if match is None:
        raise ValueError(
            f"{name}: a template's filename must carry a _vN version"
            " suffix — the version is what a ledger row's prompt_version"
            " cites, so an unversioned template cannot be pinned"
        )
    return f"v{match.group('version')}"


def build_manifest(prompts_dir: Path) -> dict[str, dict[str, dict[str, str]]]:
    """Hash every template under *prompts_dir*, in a stable order.

    Args:
        prompts_dir: The directory of ``.md`` templates.

    Returns:
        The manifest object: one entry per template, its SHA-256 and
        its filename-carried version, sorted by file name.
    """
    templates: dict[str, dict[str, str]] = {}
    for path in sorted(prompts_dir.glob(f"*{TEMPLATE_SUFFIX}")):
        if not path.is_file():
            continue
        templates[path.name] = {
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            "version": template_version(path.name),
        }
    return {"templates": templates}


def main(argv: list[str] | None = None) -> int:
    """Write the manifest for the prompts directory.

    Args:
        argv: The command line; the process's when ``None``.

    Returns:
        The exit status: 0 written, 1 a versionless template was found
        (named on stderr, manifest untouched).
    """
    parser = argparse.ArgumentParser(
        description="Write the prompt-template manifest (WO-12 AC-4).")
    parser.add_argument(
        "--dir", type=Path, default=DEFAULT_PROMPTS_DIR,
        help="the prompts directory to hash (default: the application's)")
    arguments = parser.parse_args(argv)

    prompts_dir: Path = arguments.dir
    try:
        manifest = build_manifest(prompts_dir)
    except ValueError as error:
        print(f"update_prompt_manifest: refusing: {error}", file=sys.stderr)
        return 1

    manifest_path = prompts_dir / MANIFEST_NAME
    manifest_path.write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n",
        encoding="utf-8")
    print(
        f"update_prompt_manifest: wrote {manifest_path} with"
        f" {len(manifest['templates'])} template(s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""The prompt-pin test: no prompt changes silently (WO-12 AC-4).

A prompt is code: it is reviewed like code and pinned like code. Every
prompt template under ``backend/app/llm/prompts/`` is a file whose
content hash is recorded in the committed ``manifest.json`` next to it,
written only by ``backend/scripts/update_prompt_manifest.py``. This test
compares the files with the manifest, so a prompt cannot change without
a diff in the manifest — and the manifest cannot drift from the files —
without a red test naming the file.

It reads files; it changes nothing. It is deliberately self-contained
(stdlib only, no application import): it judges a directory of files and
a JSON manifest, exactly as ``check_dev_lock.py`` judges the
requirements files.

Created once, in WO-12 Slice S2, under the owner's explicit go-ahead of
2026-12-14: this file is on the protected-path list because AC-4 names
it, and a protected check must not be editable by the orders it checks.

The rules, each its own failure:

* **No silent edit.** Every template file's SHA-256 must equal the hash
  the manifest records for it. One changed character in one template is
  one changed hash in the manifest's diff — and a red test here until
  the script is run.
* **No unrecorded template.** A template file with no manifest entry
  fails, naming the file.
* **No phantom entry.** A manifest entry naming a file that does not
  exist fails, naming the entry.
* **No versionless template.** A template whose manifest entry carries
  no version fails, and so does a filename that carries no ``_vN``
  version suffix: the version is what a ledger row's ``prompt_version``
  cites, so it must exist and be unambiguous.
* **No weak manifest.** An empty manifest with templates present fails,
  and a manifest that is not a JSON object of entries fails — the check
  must not pass vacuously.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

PROMPTS_DIR = Path(__file__).resolve().parents[1] / "app" / "llm" / "prompts"
MANIFEST_NAME = "manifest.json"

# A template is a Markdown file; the manifest itself is JSON and never a
# template. The version suffix a filename must carry: "_v" then digits,
# at the end of the stem.
_TEMPLATE_SUFFIX = ".md"
_VERSION_PATTERN = re.compile(r"_v(?P<version>\d+)$")


def _sha256(path: Path) -> str:
    """Return the SHA-256 hex digest of one file's bytes.

    Args:
        path: The file to hash.

    Returns:
        The lowercase hex digest of the file's content.
    """
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_prompt_manifest_pins_every_template() -> None:
    """Compare the templates with the manifest; fail on any drift.

    Raises:
        AssertionError: Naming each template or manifest entry that
            drifted — a hash mismatch, an unrecorded template, a phantom
            entry, or a template with no version.
    """
    problems: list[str] = []

    prompts = sorted(
        path for path in PROMPTS_DIR.glob(f"*{_TEMPLATE_SUFFIX}")
        if path.is_file()
    ) if PROMPTS_DIR.is_dir() else []

    manifest_path = PROMPTS_DIR / MANIFEST_NAME
    if not manifest_path.is_file():
        raise AssertionError(
            f"{MANIFEST_NAME} is missing from {PROMPTS_DIR}: run"
            " backend/scripts/update_prompt_manifest.py to write it"
        )

    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise AssertionError(
            f"{MANIFEST_NAME} is not readable JSON: {type(error).__name__}"
        ) from error
    if not isinstance(manifest, dict):
        raise AssertionError(
            f"{MANIFEST_NAME} must be a JSON object keyed by template"
            f" file name, got {type(manifest).__name__}"
        )
    entries = manifest.get("templates")
    if not isinstance(entries, dict) or not entries:
        raise AssertionError(
            f'{MANIFEST_NAME} must hold a non-empty "templates" object:'
            " an empty manifest cannot pin anything. Run"
            " backend/scripts/update_prompt_manifest.py"
        )

    # a weak manifest entry is no entry: every entry names a version and
    # a hash, or the manifest is red
    for name, entry in sorted(entries.items()):
        if not isinstance(entry, dict):
            problems.append(
                f"manifest entry {name!r} is not an object: an entry that"
                " pins nothing is no entry"
            )
            continue
        if not entry.get("sha256"):
            problems.append(f"manifest entry {name!r} has no sha256")
        if not entry.get("version"):
            problems.append(f"manifest entry {name!r} has no version")

    # no unrecorded template, no phantom entry
    template_names = {path.name for path in prompts}
    entry_names = set(entries)
    for name in sorted(template_names - entry_names):
        problems.append(
            f"template {name!r} has no manifest entry: run"
            " backend/scripts/update_prompt_manifest.py"
        )
    for name in sorted(entry_names - template_names):
        problems.append(
            f"manifest entry {name!r} names no template file"
        )

    # no silent edit, no versionless template
    for path in prompts:
        entry = entries.get(path.name)
        if not isinstance(entry, dict):
            continue  # already reported above
        recorded = entry.get("sha256")
        actual = _sha256(path)
        if recorded != actual:
            problems.append(
                f"template {path.name!r} does not match its manifest hash"
                f" (manifest {recorded!r}, file {actual!r}): either the"
                " template was edited without running"
                " backend/scripts/update_prompt_manifest.py, or the"
                " manifest was hand-edited"
            )
        match = _VERSION_PATTERN.search(path.stem)
        if match is None:
            problems.append(
                f"template {path.name!r} carries no _vN version suffix:"
                " a ledger row's prompt_version must cite an unambiguous"
                " version"
            )
        elif entry.get("version") != f"v{match.group('version')}":
            problems.append(
                f"template {path.name!r} manifest version"
                f" {entry.get('version')!r} does not match its filename"
                f" (expected 'v{match.group('version')}')"
            )

    assert not problems, "\n".join(problems)

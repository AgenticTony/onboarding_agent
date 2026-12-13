"""Check that BUILD-ORDER.md and .factory/tasks.json describe the same work orders.

The markdown is what people and interactive sessions build from; the queue is what the
Software Factory consumes. They are edited by hand in the same commit, and this script is the
guard that one was not edited without the other.

For every task in the queue the script finds its section in the build order and compares the
title, the acceptance criteria, the kind, dependencies, risk flags, size, file scope, added
dependencies, slices, owner steps and the out-of-scope list. It also checks the queue table.
Standard library only; run from anywhere inside the repository:

    python3 scripts/check_queue_sync.py

Exit status is 0 when everything agrees and 1 otherwise, with one line per difference.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MD_PATH = ROOT / "BUILD-ORDER.md"
QUEUE_PATH = ROOT / ".factory" / "tasks.json"

SECTION_RE = re.compile(r"^### (WO-\d{2}) — (.+)$")
AC_RE = re.compile(r"^- (AC-\d+)( \*\(manual check\)\*| )(.*)$")
CHECK_RE = re.compile(r" \*\(check: `(.*)`\)\*$")
SLICE_RE = re.compile(r"^- (S\d+[a-z]?) — (.*) \(([^)]*)\)$")
ITEM_RE = re.compile(r"`([^`]+)`")


def slug(heading: str) -> str:
    """Return a heading's GitHub-style anchor.

    Args:
        heading: The heading text without its hashes.

    Returns:
        The anchor: lower case, punctuation dropped, spaces as hyphens.
    """
    text = re.sub(r"[^a-z0-9_\- ]", "", heading.lower())
    return text.replace(" ", "-")


def split_sections(lines: list[str]) -> dict[str, list[str]]:
    """Split the build order into its work order sections.

    Args:
        lines: The file's lines.

    Returns:
        Each work order id mapped to the lines from its heading to the next heading.
    """
    sections: dict[str, list[str]] = {}
    current: list[str] | None = None
    for line in lines:
        if line.startswith("### ") or line.startswith("## ") or line == "---":
            match = SECTION_RE.match(line)
            if match:
                current = []
                sections[match.group(1)] = current
            else:
                current = None
        elif current is not None:
            current.append(line)
    return sections


def field(header: str, label: str) -> str:
    """Return one labelled value from a section's header line.

    Args:
        header: The line that starts with ``**Kind:**``.
        label: The label to read, without its asterisks and colon.

    Returns:
        The value, or an empty string when the label is absent.
    """
    match = re.search(r"\*\*" + re.escape(label) + r":\*\* (.*?)(?: · \*\*|$)", header)
    return match.group(1).strip() if match else ""


def parse_section(lines: list[str]) -> dict:
    """Parse one work order section into the fields the queue also carries.

    Args:
        lines: The section's lines, without its heading.

    Returns:
        The parsed fields.
    """
    out: dict = {"acs": [], "slices": [], "out": [], "steps": [], "scope": None,
                 "added": None, "header": ""}
    mode = ""
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("**Kind:**"):
            out["header"] = stripped
            continue
        if stripped.startswith("**Scope:**"):
            out["scope"] = ITEM_RE.findall(stripped)
            continue
        if stripped.startswith("**Dependencies added:**"):
            out["added"] = ITEM_RE.findall(stripped)
            continue
        if stripped.startswith("**Slices**"):
            mode = "slices"
            continue
        if stripped.startswith("**Out of scope:**"):
            mode = "out"
            continue
        if stripped.startswith("Owner steps"):
            mode = "steps"
            continue
        if stripped.startswith("**Acceptance criteria**"):
            mode = "acs"
            continue
        if not stripped:
            continue
        match = AC_RE.match(stripped)
        if mode == "acs" and match:
            text = match.group(3).strip()
            command = CHECK_RE.search(text)
            out["acs"].append((
                match.group(1),
                text[:command.start()] if command else text,
                match.group(2) == " *(manual check)*",
                command.group(1) if command else None,
            ))
            continue
        match = SLICE_RE.match(stripped)
        if mode == "slices" and match:
            out["slices"].append(
                (match.group(1), match.group(2),
                 [x.strip() for x in match.group(3).split(",") if x.strip()]))
            continue
        if mode == "out" and stripped.startswith("- "):
            out["out"].append(stripped[2:])
            continue
        if mode == "steps":
            step = re.match(r"^\d+\.(?: \*\(a manual check above\)\*)? (.*)$", stripped)
            if step:
                out["steps"].append(step.group(1))
    return out


def parse_queue_table(lines: list[str]) -> dict[str, list[str]]:
    """Parse the queue table into each work order's cells.

    Args:
        lines: The file's lines.

    Returns:
        Each work order id mapped to its cells (work order, phase, kind, milestone,
        depends on, risk, size, status), the leading ``#`` cell dropped.
    """
    rows: dict[str, list[str]] = {}
    for line in lines:
        if not line.startswith("| **WO-"):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        match = re.match(r"\*\*(WO-\d{2})\*\*", cells[0])
        if match:
            rows[match.group(1)] = cells[1:]
    return rows


def list_or_empty(value) -> list:
    """Return a list value, or an empty list when it is absent."""
    return list(value or [])


def compare(task: dict, section: list[str], problems: list[str]) -> None:
    """Compare one queue task with its build order section, appending every difference.

    Args:
        task: The task record from the queue.
        section: The section's lines from the build order.
        problems: The list to append differences to.
    """
    tid = task["id"]
    parsed = parse_section(section)
    header = parsed["header"]

    def diff(what: str, md, queue) -> None:
        if md != queue:
            problems.append(f"{tid}: {what} differs: build order {md!r}, queue {queue!r}")

    diff("kind", field(header, "Kind"), task["kind"])
    deps = field(header, "Depends on")
    diff("depends on", [] if deps == "—" else deps.split(", "), list_or_empty(task["depends_on"]))
    risk = field(header, "Risk")
    diff("risk", [] if risk == "—" else ITEM_RE.findall(risk), list_or_empty(task["risk"]))
    diff("size", field(header, "Size"), task["budget"]["size"])

    expected_acs = [
        (a["id"], a["text"], a["check"]["type"] == "manual",
         a["check"].get("ref") if a["check"]["type"] == "command" else None)
        for a in task["acceptance"]]
    diff("acceptance criteria", parsed["acs"], expected_acs)

    diff("scope", parsed["scope"] or [], list_or_empty((task.get("scope") or {}).get("paths")))
    diff(
        "dependencies added",
        sorted(parsed["added"] or []),
        sorted(f"{d['ecosystem']}:{d['name']}" for d in list_or_empty(task.get("dependencies"))),
    )
    diff(
        "slices",
        parsed["slices"],
        [(s["id"], s["text"], list_or_empty(s.get("acceptance_ids")))
         for s in list_or_empty(task.get("slices"))],
    )
    diff("out of scope", parsed["out"], list_or_empty(task.get("out_of_scope")))
    diff("owner steps", parsed["steps"],
         [s["text"] for s in list_or_empty(task.get("owner_steps"))])


def main() -> int:
    """Run the check.

    Returns:
        The process exit status: 0 when in sync, 1 otherwise.
    """
    lines = MD_PATH.read_text(encoding="utf-8").splitlines()
    queue = json.loads(QUEUE_PATH.read_text(encoding="utf-8"))
    tasks = queue["tasks"]
    sections = split_sections(lines)
    table = parse_queue_table(lines)
    problems: list[str] = []

    for task in tasks:
        tid = task["id"]
        if tid not in sections:
            problems.append(f"{tid}: no section in {MD_PATH.name}")
            continue
        heading = slug(f"{tid} — {task['title']}")
        if task["source"] != f"BUILD-ORDER.md#{heading}":
            problems.append(f"{tid}: source anchor does not match its heading: {task['source']}")
        compare(task, sections[tid], problems)
        if tid not in table:
            problems.append(f"{tid}: no row in the queue table")
            continue
        cells = table[tid]
        title_in_table = re.sub(r"\[([^]]+)\]\(#[^)]+\)", r"\1", cells[0])
        if title_in_table != task["title"]:
            problems.append(f"{tid}: queue table title differs: {title_in_table!r}")
        if cells[2] != task["kind"]:
            problems.append(f"{tid}: queue table kind differs: {cells[2]!r}")
        if cells[4] != ", ".join(list_or_empty(task["depends_on"])) and cells[4] != (
                ", ".join(list_or_empty(task["depends_on"])) or "—"):
            problems.append(f"{tid}: queue table depends-on differs: {cells[4]!r}")
        if cells[5] != (", ".join(list_or_empty(task["risk"])) or "—"):
            problems.append(f"{tid}: queue table risk differs: {cells[5]!r}")
        if cells[6] != task["budget"]["size"]:
            problems.append(f"{tid}: queue table size differs: {cells[6]!r}")

    known = {task["id"] for task in tasks}
    for tid in sorted(set(sections) - known):
        problems.append(f"{tid}: a section in {MD_PATH.name} has no task in the queue")
    for tid in sorted(set(table) - known):
        problems.append(f"{tid}: a queue table row has no task in the queue")

    if problems:
        print(f"{len(problems)} difference(s) between {MD_PATH.name} and {QUEUE_PATH.name}:")
        for problem in problems:
            print(f"  - {problem}")
        return 1
    print(f"OK: {len(tasks)} work orders agree between {MD_PATH.name} and "
          f"{QUEUE_PATH.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

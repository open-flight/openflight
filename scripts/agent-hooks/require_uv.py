#!/usr/bin/env python3
"""Claude Code PreToolUse hook: block bare Python tooling; this repo runs it through `uv run`.

Reads the hook payload on stdin. Exit 2 blocks the Bash call and shows stderr to the agent.
"""

from __future__ import annotations

import json
import re
import sys

TOOLS = r"(?:python3?(?:\.\d+)?|pip3?|pytest|pylint|ruff|mypy)"
# A tool at a command position: line start or after ; & | ( or a backtick, optionally behind
# env assignments, `sudo`, `exec` or `time`.
BARE_TOOL = re.compile(
    r"(?:^|[;&|(`]|\n)\s*(?:[A-Za-z_][A-Za-z0-9_]*=\S*\s+|sudo\s+|exec\s+|time\s+)*"
    + TOOLS
    + r"(?=\s|$|;|\))"
)


def offending_tool(command: str) -> str | None:
    match = BARE_TOOL.search(command)
    if not match:
        return None
    return match.group(0).strip(" \t\n;&|(`").split()[-1]


def main() -> int:
    payload = json.load(sys.stdin)
    if payload.get("tool_name") != "Bash":
        return 0
    tool = offending_tool(payload.get("tool_input", {}).get("command", ""))
    if tool is None:
        return 0
    print(
        f"Bare `{tool}` is blocked in this repo. Use `uv run {tool} ...` "
        "(or `uv add` / `uv pip` instead of pip).",
        file=sys.stderr,
    )
    return 2


if __name__ == "__main__":
    sys.exit(main())

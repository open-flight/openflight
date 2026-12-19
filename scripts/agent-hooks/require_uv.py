#!/usr/bin/env python3
"""Claude Code PreToolUse hook: block bare Python tooling; this repo runs it through `uv run`.

Reads the hook payload on stdin. Exit 2 blocks the Bash call and shows stderr to the agent.
Commands are tokenized like a shell, so quoted text and heredoc bodies are literal, and only
words in command position (after `;`, `&&`, `|`, `(`, a newline, ...) are checked.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import sys

TOOL = re.compile(r"(?:python3?(?:\.\d+)?|pip3?|pytest|pylint|ruff|mypy)")
SEPARATOR_CHARS = set(";&|()\n`")
# Words that run the next word as a command, or keep the parser in command position.
PREFIXES = {
    "sudo",
    "exec",
    "time",
    "nohup",
    "command",
    "nice",
    "env",
    "!",
    "{",
    "then",
    "do",
    "else",
    "if",
    "while",
    "until",
}
ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
HEREDOC = re.compile(r"<<-?\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\1")
SUBSTITUTION = re.compile(r"(?:\$\(|`)\s*(" + TOOL.pattern + r")(?=[\s)`;]|$)")


def _strip_heredoc_bodies(command: str) -> str:
    """Drop heredoc bodies: they are data fed to stdin, not commands."""
    out, lines, i = [], command.split("\n"), 0
    while i < len(lines):
        line = lines[i]
        out.append(line)
        delimiters = [m.group(2) for m in HEREDOC.finditer(line)]
        i += 1
        for delimiter in delimiters:
            while i < len(lines) and lines[i].strip() != delimiter:
                i += 1
            i += 1  # skip the closing delimiter line
    return "\n".join(out)


def _tokens(command: str) -> list[str] | None:
    lexer = shlex.shlex(command, posix=True, punctuation_chars=";&|()<>\n`")
    lexer.whitespace = " \t\r"
    lexer.whitespace_split = True
    try:
        return list(lexer)
    except ValueError:  # unbalanced quotes: let the shell report it
        return None


def _command_words(tokens: list[str]) -> list[str]:
    """The word each simple command runs, after env assignments and prefixes like `env`/`sudo`."""
    words: list[str] = []
    at_command = True
    after_prefix = False
    skip_redirect_target = False
    for token in tokens:
        if skip_redirect_target:
            skip_redirect_target = False
        elif token and set(token) <= set("<>"):
            skip_redirect_target = True
        elif token and set(token) <= SEPARATOR_CHARS:
            at_command, after_prefix = True, False
        elif not at_command:
            continue
        elif token in PREFIXES:
            after_prefix = True
        elif ASSIGNMENT.match(token) or (after_prefix and token.startswith("-")):
            continue  # `FOO=1 pytest`, `env -i pytest`
        else:
            words.append(token)
            at_command = False
    return words


def offending_tool(command: str) -> str | None:
    command = _strip_heredoc_bodies(command)
    tokens = _tokens(command)
    if tokens is not None:
        for word in _command_words(tokens):
            name = os.path.basename(word)
            if TOOL.fullmatch(name):
                return name
    # Command substitution runs even inside double quotes; single quotes keep it literal.
    unquoted = re.sub(r"'[^']*'", "''", command)
    match = SUBSTITUTION.search(unquoted)
    return match.group(1) if match else None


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

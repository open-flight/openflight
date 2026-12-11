"""The project PreToolUse hook blocks bare Python tooling and allows `uv run`."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
HOOK = ROOT / "scripts" / "agent-hooks" / "require_uv.py"


def run_hook(command: str, tool_name: str = "Bash") -> subprocess.CompletedProcess:
    payload = {"tool_name": tool_name, "tool_input": {"command": command}}
    return subprocess.run(
        [sys.executable, str(HOOK)],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.parametrize(
    "command",
    [
        "python scripts/foo.py",
        "python3 -m pytest",
        "python3.12 -c 'print(1)'",
        "pytest tests/ -v",
        "pip install numpy",
        "pip3 install numpy",
        "pylint src/openflight",
        "ruff check src",
        "cd src && pytest -q",
        "ls; python x.py",
        "echo hi | python -",
        "FOO=1 pytest tests",
        "(pytest)",
        "git status\npytest",
        # Prefixes that still run the tool.
        "env PYTHONPATH=src pytest tests/ -q",
        "env -i PATH=/usr/bin python3 x.py",
        "time pytest",
        "sudo pip install numpy",
        "/usr/bin/python3 x.py",
        ".venv/bin/pytest -q",
        "if true; then pytest; fi",
        "cat out.txt > log && ruff check src",
        # Command substitution runs, even inside double quotes.
        "echo $(pytest -q)",
        'echo "$(python -V)"',
        "echo `pytest -q`",
    ],
)
def test_blocks_bare_tools(command):
    result = run_hook(command)
    assert result.returncode == 2
    assert "uv run" in result.stderr


@pytest.mark.parametrize(
    "command",
    [
        "uv run pytest tests/ -v",
        "uv run python scripts/foo.py",
        "uv pip list",
        "uv add numpy",
        "uv run pylint src/openflight/ --fail-under=9",
        "cd ui && npm run lint",
        "grep -rn python src",
        "git commit -m 'fix pytest flake'",
        "ls tests/pytest_helpers",
        "cat pyproject.toml",
        "",
        # Literal text is not a command: heredoc bodies, quoted strings.
        "git commit -q -F - <<'EOF'\nfix flaky test\n\npytest tests/ -q\nEOF",
        "cat > notes.md <<EOF\npython scripts/foo.py\nEOF\nuv run pytest -q",
        'git commit -m "speed up tests\n\npytest tests/ -q now takes 3s"',
        "echo 'pytest tests/'",
        "echo '$(pytest)'",
        "uv run env FOO=1 pytest",
        "echo python",
        "echo 'unterminated",
    ],
)
def test_allows_uv_and_unrelated_commands(command):
    assert run_hook(command).returncode == 0


def test_ignores_other_tools():
    assert run_hook("pytest", tool_name="Read").returncode == 0


def test_project_settings_register_the_hook():
    settings = json.loads((ROOT / ".claude" / "settings.json").read_text())
    commands = [
        hook["command"]
        for entry in settings["hooks"]["PreToolUse"]
        if entry["matcher"] == "Bash"
        for hook in entry["hooks"]
    ]
    assert any("scripts/agent-hooks/require_uv.py" in c for c in commands)

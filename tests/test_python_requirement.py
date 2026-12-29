"""OpenFlight requires the Python that ships with current Raspberry Pi OS.

Raspberry Pi OS Trixie (Debian 13) ships Python 3.13. The kiosk's camera
environment is built from the system interpreter (``/usr/bin/python3``) so it
can see Pi OS's Picamera2, which means the OS's own Python must meet the
requirement. These tests keep every place that states the minimum in step.
"""

import re
import shutil
import subprocess
import tomllib
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
HELPER = REPO_ROOT / "scripts" / "require-python.sh"
MINIMUM = (3, 13)


def _requires_python() -> str:
    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    return pyproject["project"]["requires-python"]


def _helper_minimum() -> tuple[int, int]:
    match = re.search(r'^OPENFLIGHT_MIN_PYTHON="(\d+)\.(\d+)"$', HELPER.read_text(encoding="utf-8"), re.M)
    assert match, "require-python.sh must set OPENFLIGHT_MIN_PYTHON"
    return int(match.group(1)), int(match.group(2))


def test_pyproject_requires_the_minimum():
    assert _requires_python() == ">=3.13"


def test_ruff_targets_the_minimum():
    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert pyproject["tool"]["ruff"]["target-version"] == "py313"


def test_shell_helper_minimum_matches_pyproject():
    assert _helper_minimum() == MINIMUM


@pytest.mark.parametrize("workflow", sorted((REPO_ROOT / ".github" / "workflows").glob("*.yml")))
def test_ci_never_runs_an_unsupported_python(workflow):
    text = workflow.read_text(encoding="utf-8")
    versions = re.findall(r'"(3\.\d+)"', " ".join(
        line for line in text.splitlines() if "python" in line.lower()
    ))
    for version in versions:
        major, minor = (int(part) for part in version.split("."))
        assert (major, minor) >= MINIMUM, f"{workflow.name} runs Python {version}"


def test_contributing_states_the_minimum():
    text = (REPO_ROOT / "CONTRIBUTING.md").read_text(encoding="utf-8")
    assert "Python 3.13 or higher" in text
    assert "Python 3.10" not in text


def test_pi_setup_guide_names_trixie():
    text = (REPO_ROOT / "docs" / "setup" / "raspberry-pi.md").read_text(encoding="utf-8")
    assert "Trixie" in text
    assert "Python 3.13" in text


def test_setup_script_uses_the_shared_check():
    text = (REPO_ROOT / "scripts" / "setup" / "setup.sh").read_text(encoding="utf-8")
    assert 'source "$SCRIPT_DIR/../require-python.sh"' in text
    assert "openflight_python_meets_min python3" in text
    assert "3.9" not in text


def test_kiosk_checks_the_system_python_before_building_the_camera_env():
    script = (REPO_ROOT / "scripts" / "start-kiosk.sh").read_text(encoding="utf-8")
    camera_branch = script[script.index("if has_camera_arg; then") : script.index("UV_SYNC_ARGS+=(--extra camera)")]
    check = camera_branch.index("openflight_python_meets_min /usr/bin/python3")
    assert check < camera_branch.index("uv venv --clear --system-site-packages")


def test_helper_has_lf_newlines():
    assert b"\r" not in HELPER.read_bytes()


bash = pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")


def _fake_python(tmp_path: Path, version: str | None) -> Path:
    exe = tmp_path / "python3"
    if version is None:
        body = "#!/usr/bin/env bash\nexit 1\n"
    else:
        major, minor = version.split(".")[:2]
        body = f"#!/usr/bin/env bash\necho '{major}.{minor}'\n"
    exe.write_bytes(body.encode("utf-8"))
    exe.chmod(0o755)
    return exe


def _run_helper(tmp_path: Path, call: str) -> subprocess.CompletedProcess:
    """Source the helper in a script file and run one call (``bash -c`` with a
    multi-line argument is mangled on Windows)."""
    helper = tmp_path / "require-python.sh"
    helper.write_bytes(HELPER.read_bytes().replace(b"\r\n", b"\n"))
    script = tmp_path / "run.sh"
    script.write_bytes(f'source "{helper.as_posix()}"\n{call}\n'.encode("utf-8"))
    # shutil.which, not a bare "bash": on Windows, CreateProcess finds WSL's
    # System32\bash.exe first, which cannot see these paths.
    return subprocess.run(
        [shutil.which("bash"), script.as_posix()], capture_output=True, text=True, check=False
    )


def _meets(tmp_path: Path, python: str) -> subprocess.CompletedProcess:
    return _run_helper(tmp_path, f"openflight_python_meets_min '{python}'")


@bash
@pytest.mark.parametrize(
    ("version", "ok"),
    [("3.11", False), ("3.12", False), ("3.13", True), ("3.14", True), ("4.0", True), ("2.7", False)],
)
def test_helper_compares_versions(tmp_path, version, ok):
    python = _fake_python(tmp_path, version)
    assert (_meets(tmp_path, python.as_posix()).returncode == 0) is ok


@bash
def test_helper_fails_on_a_broken_interpreter(tmp_path):
    assert _meets(tmp_path, _fake_python(tmp_path, None).as_posix()).returncode != 0


@bash
def test_helper_fails_on_a_missing_interpreter(tmp_path):
    assert _meets(tmp_path, (tmp_path / "nope").as_posix()).returncode != 0


@bash
def test_install_hint_points_at_trixie(tmp_path):
    out = _run_helper(tmp_path, "openflight_python_install_hint").stdout
    assert "latest Raspberry Pi OS" in out
    assert "keep your OS updated" in out
    assert "Trixie" in out
    assert "3.13" in out

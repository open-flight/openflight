"""Every third-party import under src/openflight must be declared in pyproject.toml."""

import ast
import re
import sys
from importlib.metadata import packages_distributions
from pathlib import Path

if sys.version_info >= (3, 11):
    import tomllib
else:  # pragma: no cover
    import tomli as tomllib

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src" / "openflight"

# Modules that are optional at runtime and are not installed in the dev
# environment, mapped to the distribution that must be declared for them.
# picamera2 ships with Raspberry Pi OS and is deliberately not a pip dependency.
UNINSTALLED_MODULES = {
    "cv2": "opencv-python-headless",
    "picamera2": None,
    # Camera tracking is disabled in pyproject.toml; camera/tracker.py is not imported at runtime.
    "supervision": None,
    "trackers": None,
    "ultralytics": None,
    "bless": "bless",
    "gpiozero": "gpiozero",
    "lgpio": "lgpio",
    "smbus2": "smbus2",
    "eventlet": "eventlet",
    "tomli": "tomli",
}


def _normalize(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _declared_distributions() -> set[str]:
    data = tomllib.loads((ROOT / "pyproject.toml").read_text())
    specs = list(data["project"].get("dependencies", []))
    for group in data["project"].get("optional-dependencies", {}).values():
        specs.extend(group)
    for group in data.get("dependency-groups", {}).values():
        specs.extend(s for s in group if isinstance(s, str))
    return {_normalize(re.split(r"[\s<>=!~;\[@]", spec, maxsplit=1)[0]) for spec in specs}


def _imported_top_level_modules() -> dict[str, Path]:
    found: dict[str, Path] = {}
    for path in SRC.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(), filename=str(path))):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                names = [node.module]
            else:
                continue
            for name in names:
                found.setdefault(name.split(".")[0], path)
    return found


def test_third_party_imports_are_declared():
    declared = _declared_distributions()
    installed = packages_distributions()
    missing = []
    for module, path in sorted(_imported_top_level_modules().items()):
        if module in sys.stdlib_module_names or module == "openflight":
            continue
        if module in UNINSTALLED_MODULES:
            dists = [UNINSTALLED_MODULES[module]] if UNINSTALLED_MODULES[module] else []
        else:
            # CI installs only the base dependencies, so fall back to the module name
            # as the distribution name when it is not installed.
            dists = installed.get(module) or [module]
        if dists and not any(_normalize(d) in declared for d in dists):
            missing.append(f"{module} -> {dists} (imported by {path.relative_to(ROOT)})")
    assert not missing, "Undeclared third-party imports:\n" + "\n".join(missing)

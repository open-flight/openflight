"""Agent instruction files stay small, single-sourced and free of dead references."""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

# Byte budgets: grow these only with evidence (an ablation run) that the text earns its context.
AGENT_DOCS = {
    ROOT / "AGENTS.md": 1600,
}

PATH_LIKE = re.compile(r"`([A-Za-z0-9_.\-]+(?:/[A-Za-z0-9_.\-]*)+)`")


def test_claude_md_only_imports_agents_md():
    assert (ROOT / "CLAUDE.md").read_text() == "@AGENTS.md\n"


@pytest.mark.parametrize("doc,budget", AGENT_DOCS.items(), ids=lambda v: getattr(v, "name", v))
def test_agent_doc_within_budget(doc, budget):
    assert len(doc.read_bytes()) <= budget


@pytest.mark.parametrize("doc", AGENT_DOCS, ids=lambda p: str(p.relative_to(ROOT)))
def test_agent_doc_paths_exist(doc):
    text = re.sub(r"```.*?```", "", doc.read_text(), flags=re.S)
    missing = [
        ref
        for ref in PATH_LIKE.findall(text)
        if not (ROOT / ref).exists() and not (doc.parent / ref).exists()
    ]
    assert not missing, f"{doc.relative_to(ROOT)} references missing paths: {missing}"


def test_skill_links_resolve():
    skills = ROOT / ".claude" / "skills"
    entries = list(skills.iterdir()) if skills.is_dir() else []
    broken = [p.name for p in entries if p.is_symlink() and not p.exists()]
    assert not broken, f"Broken skill symlinks in .claude/skills: {broken}"

"""Validation tests for the universal AI SKILL.md document (Roadmap 4.6)."""
from __future__ import annotations

from pathlib import Path

from cli.main import build_parser

SKILL_PATH = Path(__file__).resolve().parent.parent / "skills" / "fast-blf-analysis" / "SKILL.md"


def test_ai_skill_frontmatter_and_workflow_contract():
    assert SKILL_PATH.is_file(), f"Missing {SKILL_PATH}"
    text = SKILL_PATH.read_text(encoding="utf-8")

    # Standard Agent Skill YAML frontmatter
    assert text.startswith("---\n")
    parts = text.split("---\n", 2)
    assert len(parts) >= 3
    frontmatter = parts[1]
    assert "name: fast-blf-analysis" in frontmatter
    assert "description:" in frontmatter

    # Covers the 4-stage low-token workflow & all 5 CLI / MCP primitives
    for token in (
        "inspect",
        "stats",
        "eval",
        "find-events",
        "slice",
        "export-report",
        "blf_inspect",
        "blf_stats_eval",
        "blf_find_events",
        "blf_slice",
        "blf_export_report",
        "schema_version",
    ):
        assert token in text, f"SKILL.md missing required token {token!r}"


def test_ai_skill_documented_flags_match_cli_parser():
    text = SKILL_PATH.read_text(encoding="utf-8")
    parser = build_parser()
    subparsers_action = next(
        a for a in parser._actions if hasattr(a, "choices") and isinstance(a.choices, dict)
    )
    all_flags: set[str] = set()
    for subparser in subparsers_action.choices.values():
        for act in subparser._actions:
            all_flags.update(act.option_strings)

    documented_flags = (
        "--blf",
        "--dbc",
        "--only-active",
        "--keyword",
        "--limit",
        "--signal",
        "--start",
        "--end",
        "--expr",
        "--var",
        "--name",
        "--unit",
        "--condition",
        "--min-duration",
        "--max-events",
        "--state-change",
        "--max-points",
        "--format",
        "--output",
        "--title",
        "--conclusion",
        "--annotation",
        "--annotations-json",
        "--pretty",
    )
    for flag in documented_flags:
        assert flag in text, f"Flag {flag} not documented in SKILL.md"
        assert flag in all_flags, f"Documented flag {flag} missing from CLI parser"

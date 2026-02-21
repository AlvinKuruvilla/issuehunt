"""Tests for CLI and JSON output formatting."""

from __future__ import annotations

import json

from issuehunt.models import ScoreBreakdown, ScoredIssue
from issuehunt.formatter import format_cli, format_json


# ── CLI format ──────────────────────────────────────────────────

class TestFormatCli:
    def test_empty_results(self):
        assert format_cli([]) == "No matching issues found."

    def test_contains_rank_and_repo(self, sample_issue):
        scored = ScoredIssue(
            issue=sample_issue,
            score=ScoreBreakdown(0.8, 0.7, 0.6, 0.5, 0.5),
            estimated_effort="small",
            reasons=["Rust language match"],
        )
        output = format_cli([scored])
        assert "[1]" in output
        assert "owner/repo#42" in output

    def test_contains_score(self, sample_issue):
        scored = ScoredIssue(
            issue=sample_issue,
            score=ScoreBreakdown(0.8, 0.7, 0.6, 0.5, 0.5),
            estimated_effort="small",
            reasons=[],
        )
        output = format_cli([scored])
        assert "Score:" in output

    def test_contains_effort(self, sample_issue):
        scored = ScoredIssue(
            issue=sample_issue,
            score=ScoreBreakdown(0.5, 0.5, 0.5, 0.5, 0.5),
            estimated_effort="small",
            reasons=[],
        )
        output = format_cli([scored])
        assert "Small (~4-8h)" in output

    def test_contains_reasons(self, sample_issue):
        scored = ScoredIssue(
            issue=sample_issue,
            score=ScoreBreakdown(0.5, 0.5, 0.5, 0.5, 0.5),
            estimated_effort="small",
            reasons=["Has CONTRIBUTING.md", "Active repo"],
        )
        output = format_cli([scored])
        assert "Has CONTRIBUTING.md" in output
        assert "Active repo" in output

    def test_explain_shows_breakdown(self, sample_issue):
        scored = ScoredIssue(
            issue=sample_issue,
            score=ScoreBreakdown(0.8, 0.7, 0.6, 0.5, 0.5),
            estimated_effort="small",
            reasons=[],
        )
        output = format_cli([scored], explain=True)
        assert "Relevance:" in output
        assert "Activity:" in output
        assert "Feasibility:" in output
        assert "Weighted base:" in output
        assert "Final:" in output

    def test_explain_shows_effort_fit_when_penalized(self, sample_issue):
        scored = ScoredIssue(
            issue=sample_issue,
            score=ScoreBreakdown(0.8, 0.7, 0.6, 0.5, 0.5, effort_fit=0.4),
            estimated_effort="small",
            reasons=[],
        )
        output = format_cli([scored], explain=True)
        assert "Effort fit:" in output
        assert "0.40" in output


# ── JSON format ─────────────────────────────────────────────────

class TestFormatJson:
    def test_valid_json(self, sample_issue):
        scored = ScoredIssue(
            issue=sample_issue,
            score=ScoreBreakdown(0.8, 0.7, 0.6, 0.5, 0.5),
            estimated_effort="small",
            reasons=["Test reason"],
        )
        output = format_json([scored])
        data = json.loads(output)
        assert isinstance(data, list)
        assert len(data) == 1
        assert data[0]["repo"] == "owner/repo"
        assert data[0]["number"] == 42

    def test_json_explain_includes_breakdown(self, sample_issue):
        scored = ScoredIssue(
            issue=sample_issue,
            score=ScoreBreakdown(0.8, 0.7, 0.6, 0.5, 0.5),
            estimated_effort="small",
            reasons=[],
        )
        output = format_json([scored], explain=True)
        data = json.loads(output)
        assert "breakdown" in data[0]
        assert "relevance" in data[0]["breakdown"]
        assert "weighted_base" in data[0]["breakdown"]
        assert "effort_fit" in data[0]["breakdown"]
        assert "final" in data[0]["breakdown"]

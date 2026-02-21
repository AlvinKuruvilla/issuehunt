"""Tests for the scoring engine."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from issuehunt.models import Issue, ParsedQuery, RepoMeta, ScoreBreakdown
from issuehunt.scoring import score_issues


# ── ScoreBreakdown ──────────────────────────────────────────────

class TestScoreBreakdown:
    def test_total_weights_sum(self):
        """All weights should sum to 1.0 when effort_fit is 1.0."""
        b = ScoreBreakdown(1.0, 1.0, 1.0, 1.0, 1.0)
        assert abs(b.total - 1.0) < 1e-9

    def test_total_zero(self):
        b = ScoreBreakdown(0.0, 0.0, 0.0, 0.0, 0.0)
        assert b.total == 0.0

    def test_display_score_max(self):
        b = ScoreBreakdown(1.0, 1.0, 1.0, 1.0, 1.0)
        assert b.display_score == 10.0

    def test_display_score_zero(self):
        b = ScoreBreakdown(0.0, 0.0, 0.0, 0.0, 0.0)
        assert b.display_score == 0.0

    def test_relevance_weight(self):
        b = ScoreBreakdown(relevance=1.0)
        assert abs(b.total - 0.30) < 1e-9

    def test_activity_weight(self):
        b = ScoreBreakdown(activity=1.0)
        assert abs(b.total - 0.25) < 1e-9

    def test_feasibility_weight(self):
        b = ScoreBreakdown(feasibility=1.0)
        assert abs(b.total - 0.20) < 1e-9

    def test_maintainability_weight(self):
        b = ScoreBreakdown(maintainability=1.0)
        assert abs(b.total - 0.15) < 1e-9

    def test_contribution_weight(self):
        b = ScoreBreakdown(contribution=1.0)
        assert abs(b.total - 0.10) < 1e-9

    def test_effort_fit_multiplier(self):
        """effort_fit < 1.0 should crush the total score."""
        full = ScoreBreakdown(1.0, 1.0, 1.0, 1.0, 1.0, effort_fit=1.0)
        crushed = ScoreBreakdown(1.0, 1.0, 1.0, 1.0, 1.0, effort_fit=0.5)
        assert abs(crushed.total - full.total * 0.5) < 1e-9

    def test_effort_fit_default_is_one(self):
        b = ScoreBreakdown(0.5, 0.5, 0.5, 0.5, 0.5)
        assert b.effort_fit == 1.0


# ── Scoring engine ──────────────────────────────────────────────

class TestScoring:
    def test_returns_scored_issues(self, sample_issue, sample_query):
        results = score_issues([sample_issue], sample_query)
        assert len(results) == 1
        assert results[0].issue is sample_issue

    def test_score_in_valid_range(self, sample_issue, sample_query):
        results = score_issues([sample_issue], sample_query)
        assert 0.0 <= results[0].score.total <= 1.0

    def test_display_score_range(self, sample_issue, sample_query):
        results = score_issues([sample_issue], sample_query)
        assert 0.0 <= results[0].score.display_score <= 10.0

    def test_reasons_not_empty(self, sample_issue, sample_query):
        results = score_issues([sample_issue], sample_query)
        assert len(results[0].reasons) > 0

    def test_effort_estimated(self, sample_issue, sample_query):
        results = score_issues([sample_issue], sample_query)
        assert results[0].estimated_effort in ("trivial", "small", "medium", "large")

    def test_sorting_order(self, sample_issue, bare_issue, sample_query):
        results = score_issues([bare_issue, sample_issue], sample_query)
        assert results[0].score.total >= results[1].score.total

    def test_language_match_boosts_relevance(self, sample_issue, sample_query):
        """Rust issue + Rust query → positive relevance."""
        results = score_issues([sample_issue], sample_query)
        assert results[0].score.relevance > 0.0

    def test_no_language_match(self, sample_issue):
        query = ParsedQuery(raw_query="python bug", languages=["python"])
        results = score_issues([sample_issue], query)
        # Rust repo should not match python — language match uses primary lang only
        assert results[0].score.relevance < 0.4

    def test_good_first_issue_boosts_feasibility(self, sample_issue, sample_query):
        """Issue labeled 'good first issue' gets feasibility boost."""
        results = score_issues([sample_issue], sample_query)
        assert results[0].score.feasibility > 0.5

    def test_active_repo_boosts_activity(self, sample_issue, sample_query):
        """Recently pushed repo → higher activity score."""
        results = score_issues([sample_issue], sample_query)
        assert results[0].score.activity > 0.3

    def test_dormant_repo_low_maintainability(self, bare_issue):
        """Repo not pushed in 8+ months → lower maintainability."""
        query = ParsedQuery(raw_query="bug")
        results = score_issues([bare_issue], query)
        assert results[0].score.maintainability < 0.5

    def test_contributing_md_boosts_contribution(self, sample_issue, sample_query):
        """Repo with CONTRIBUTING.md → higher contribution score."""
        results = score_issues([sample_issue], sample_query)
        assert results[0].score.contribution > 0.5

    def test_no_contributing_lower_score(self, bare_issue):
        """Repo without CONTRIBUTING.md → lower contribution score."""
        query = ParsedQuery(raw_query="bug")
        results = score_issues([bare_issue], query)
        assert results[0].score.contribution <= 0.5

    # ── Effort-fit tests ────────────────────────────────────────

    def test_overscope_gets_penalized(self):
        """A 'large' issue with a 'small' time budget gets effort_fit < 1."""
        large_issue = Issue(
            number=99,
            title="Rewrite the entire authentication system",
            body="x" * 3000 + " refactor architecture redesign",
            html_url="https://github.com/big/repo/issues/99",
            labels=["feature"],
            comments_count=25,
            created_at=datetime(2026, 2, 1, tzinfo=timezone.utc),
            updated_at=datetime(2026, 2, 18, tzinfo=timezone.utc),
            repo=RepoMeta(
                full_name="big/repo", stars=1000, forks=100,
                pushed_at=datetime(2026, 2, 15, tzinfo=timezone.utc),
                archived=False, language="python", topics=[],
                has_readme=True, has_contributing=True, has_ci=True,
            ),
        )
        query = ParsedQuery(
            raw_query="small python bug",
            languages=["python"],
            effort="small",
            time_budget_hours=8.0,
            time_budget_source="effort",
        )
        results = score_issues([large_issue], query)
        assert results[0].score.effort_fit < 1.0

    def test_explicit_time_more_lenient_than_effort(self):
        """Explicit time source should have a higher floor than effort-inferred."""
        large_issue = Issue(
            number=99,
            title="Rewrite the entire authentication system",
            body="x" * 3000 + " refactor architecture redesign",
            html_url="https://github.com/big/repo/issues/99",
            labels=["feature"],
            comments_count=25,
            created_at=datetime(2026, 2, 1, tzinfo=timezone.utc),
            updated_at=datetime(2026, 2, 18, tzinfo=timezone.utc),
            repo=RepoMeta(
                full_name="big/repo", stars=1000, forks=100,
                pushed_at=datetime(2026, 2, 15, tzinfo=timezone.utc),
                archived=False, language="python", topics=[],
                has_readme=True, has_contributing=True, has_ci=True,
            ),
        )
        # Same budget, different source
        effort_query = ParsedQuery(
            raw_query="small python bug",
            languages=["python"],
            effort="small",
            time_budget_hours=8.0,
            time_budget_source="effort",
        )
        explicit_query = ParsedQuery(
            raw_query="python bug",
            languages=["python"],
            time_budget_hours=8.0,
            time_budget_source="explicit",
        )
        effort_results = score_issues([large_issue], effort_query)
        explicit_results = score_issues([large_issue], explicit_query)
        # Explicit should be more lenient (higher effort_fit)
        assert explicit_results[0].score.effort_fit > effort_results[0].score.effort_fit

    def test_within_budget_no_penalty(self, sample_issue):
        """A trivial issue with a generous time budget gets effort_fit == 1."""
        query = ParsedQuery(
            raw_query="rust bug",
            languages=["rust"],
            time_budget_hours=80.0,  # plenty of time
        )
        results = score_issues([sample_issue], query)
        assert results[0].score.effort_fit == 1.0

    def test_no_budget_no_penalty(self, sample_issue):
        """No time_budget_hours → effort_fit stays 1.0."""
        query = ParsedQuery(raw_query="rust bug", languages=["rust"])
        results = score_issues([sample_issue], query)
        assert results[0].score.effort_fit == 1.0

    def test_stale_label_penalizes_contribution(self):
        """Issue with 'stale' label → lower contribution score."""
        stale_issue = Issue(
            number=10,
            title="Old bug",
            body="Something broken",
            html_url="https://github.com/owner/repo/issues/10",
            labels=["stale"],
            comments_count=0,
            created_at=datetime(2025, 1, 1, tzinfo=timezone.utc),
            updated_at=datetime(2025, 1, 1, tzinfo=timezone.utc),
            repo=RepoMeta(
                full_name="owner/repo", stars=100, forks=10,
                pushed_at=datetime(2025, 1, 1, tzinfo=timezone.utc),
                archived=False, language="python", topics=[],
            ),
        )
        query = ParsedQuery(raw_query="bug")
        results = score_issues([stale_issue], query)
        assert results[0].score.contribution < 0.5

    def test_generic_topic_reduced_relevance(self):
        """Generic topics like 'cli' and 'bug' should not inflate relevance."""
        issue = Issue(
            number=5,
            title="CLI tool crashes",
            body="The CLI crashes on startup",
            html_url="https://github.com/owner/tool/issues/5",
            labels=[],
            comments_count=1,
            created_at=datetime(2026, 2, 1, tzinfo=timezone.utc),
            updated_at=datetime(2026, 2, 18, tzinfo=timezone.utc),
            repo=RepoMeta(
                full_name="owner/tool", stars=100, forks=10,
                pushed_at=datetime(2026, 2, 15, tzinfo=timezone.utc),
                archived=False, language="rust", topics=["cli"],
            ),
        )
        # Query with only generic topics
        query = ParsedQuery(
            raw_query="cli bug",
            topics=["cli"],
            keywords=["bug"],
            languages=["rust"],
        )
        results = score_issues([issue], query)
        # Generic topic "cli" should give at most partial credit (0.3 * fraction)
        assert results[0].score.relevance < 0.7

    def test_generic_only_relevance_capped_at_045(self):
        """When only language + generic topics match, relevance caps at 0.45."""
        issue = Issue(
            number=6,
            title="CLI flag parsing is wrong",
            body="The --verbose flag is ignored",
            html_url="https://github.com/owner/tool/issues/6",
            labels=[],
            comments_count=1,
            created_at=datetime(2026, 2, 1, tzinfo=timezone.utc),
            updated_at=datetime(2026, 2, 18, tzinfo=timezone.utc),
            repo=RepoMeta(
                full_name="owner/tool", stars=100, forks=10,
                pushed_at=datetime(2026, 2, 15, tzinfo=timezone.utc),
                archived=False, language="rust", topics=["cli"],
            ),
        )
        query = ParsedQuery(
            raw_query="small rust cli bug",
            topics=["cli"],
            keywords=["bug"],
            languages=["rust"],
        )
        results = score_issues([issue], query)
        # Language match (0.4) + reduced generic topic credit → capped at 0.45
        assert results[0].score.relevance <= 0.45

    def test_specific_topic_match_not_capped(self):
        """Specific topic match should NOT be capped — can exceed 0.45."""
        issue = Issue(
            number=7,
            title="Security vulnerability in auth module",
            body="An XSS attack is possible via the login form",
            html_url="https://github.com/owner/app/issues/7",
            labels=["security"],
            comments_count=2,
            created_at=datetime(2026, 2, 1, tzinfo=timezone.utc),
            updated_at=datetime(2026, 2, 18, tzinfo=timezone.utc),
            repo=RepoMeta(
                full_name="owner/app", stars=200, forks=20,
                pushed_at=datetime(2026, 2, 15, tzinfo=timezone.utc),
                archived=False, language="rust", topics=["security", "web"],
            ),
        )
        query = ParsedQuery(
            raw_query="rust security",
            topics=["security"],
            languages=["rust"],
        )
        results = score_issues([issue], query)
        # "security" is a specific topic → full weight, no cap
        assert results[0].score.relevance > 0.45

    def test_specific_match_beats_generic_only(self):
        """Issue with specific topic match should rank higher than generic-only."""
        generic_issue = Issue(
            number=8,
            title="CLI output is wrong",
            body="Output is garbled",
            html_url="https://github.com/owner/tool/issues/8",
            labels=[],
            comments_count=1,
            created_at=datetime(2026, 2, 1, tzinfo=timezone.utc),
            updated_at=datetime(2026, 2, 18, tzinfo=timezone.utc),
            repo=RepoMeta(
                full_name="owner/tool", stars=100, forks=10,
                pushed_at=datetime(2026, 2, 15, tzinfo=timezone.utc),
                archived=False, language="rust", topics=["cli"],
            ),
        )
        specific_issue = Issue(
            number=9,
            title="Parser crashes on unicode input",
            body="The parser panics when given non-ASCII",
            html_url="https://github.com/owner/tool/issues/9",
            labels=[],
            comments_count=1,
            created_at=datetime(2026, 2, 1, tzinfo=timezone.utc),
            updated_at=datetime(2026, 2, 18, tzinfo=timezone.utc),
            repo=RepoMeta(
                full_name="owner/tool", stars=100, forks=10,
                pushed_at=datetime(2026, 2, 15, tzinfo=timezone.utc),
                archived=False, language="rust", topics=["cli", "parser"],
            ),
        )
        # "parser" is specific, "cli" is generic
        query = ParsedQuery(
            raw_query="rust cli parser",
            topics=["cli", "parser"],
            languages=["rust"],
        )
        results = score_issues([generic_issue, specific_issue], query)
        generic_rel = [r for r in results if r.issue.number == 8][0].score.relevance
        specific_rel = [r for r in results if r.issue.number == 9][0].score.relevance
        # Specific match should meaningfully beat generic-only
        assert specific_rel > generic_rel + 0.1

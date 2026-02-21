"""Tests for two-pass retrieval with post-validation."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import pytest

from issuehunt.formatter import format_cli, format_json
from issuehunt.github_client import (
    BUG_EXCLUSION_LABELS,
    BUG_INDICATORS,
    TOPIC_SYNONYMS,
    GitHubClient,
)
from issuehunt.models import (
    Issue,
    ParsedQuery,
    RepoMeta,
    ScoreBreakdown,
    ScoredIssue,
)


# ── Helpers ──────────────────────────────────────────────────────

def _make_issue(
    number: int,
    *,
    url_slug: str = "owner/repo",
    title: str = "",
    body: str = "",
    labels: list[str] | None = None,
) -> Issue:
    return Issue(
        number=number,
        title=title or f"Issue {number}",
        body=body or "generic body",
        html_url=f"https://github.com/{url_slug}/issues/{number}",
        labels=labels if labels is not None else [],
        comments_count=1,
        created_at=datetime(2026, 2, 1, tzinfo=timezone.utc),
        updated_at=datetime(2026, 2, 15, tzinfo=timezone.utc),
        repo=RepoMeta(
            full_name=url_slug,
            stars=100,
            forks=10,
            pushed_at=datetime(2026, 2, 14, tzinfo=timezone.utc),
            archived=False,
            language="rust",
            topics=["cli"],
        ),
    )


def _cli_bug_issue(number: int) -> Issue:
    """Issue that passes both CLI and bug intent checks."""
    return _make_issue(
        number,
        title=f"Fix panic in CLI argument parsing #{number}",
        body="The argv parser crashes when --verbose flag is passed with no value",
        labels=["bug", "good first issue"],
    )


def _cli_only_issue(number: int) -> Issue:
    """Issue that passes CLI intent but NOT bug intent."""
    return _make_issue(
        number,
        title=f"Add --verbose flag to CLI #{number}",
        body="The command line tool should support a verbose option",
        labels=["enhancement"],
    )


def _bug_only_issue(number: int) -> Issue:
    """Issue that passes bug intent but NOT CLI intent."""
    return _make_issue(
        number,
        title=f"Fix crash in data processing #{number}",
        body="The data pipeline panics on empty input",
        labels=["bug"],
    )


def _neither_issue(number: int) -> Issue:
    """Issue that passes neither CLI nor bug intent."""
    return _make_issue(
        number,
        title=f"Add support for new format #{number}",
        body="This is a feature request for a new serialization format",
        labels=["enhancement"],
    )


# ── TestSynonymExpansion ─────────────────────────────────────────

class TestSynonymExpansion:
    def test_known_topic_expands(self):
        clause = GitHubClient._build_synonym_clause(["cli"])
        assert clause is not None
        assert "cli" in clause
        assert '"command line"' in clause
        assert "OR" in clause

    def test_cli_includes_key_terms(self):
        """The GitHub clause uses the top N most-specific terms."""
        clause = GitHubClient._build_synonym_clause(["cli"])
        # First few terms make it into the GitHub clause
        assert "cli" in clause
        assert "argv" in clause

    def test_multi_word_terms_quoted(self):
        clause = GitHubClient._build_synonym_clause(["cli"])
        # Multi-word phrases should be quoted for GitHub search
        assert '"command line"' in clause
        # Hyphenated terms should also be quoted (bare `-` is NOT in GH search)
        assert '"command-line"' in clause
        # Single-word terms should NOT be quoted
        assert '"cli"' not in clause
        assert '"argv"' not in clause

    def test_clause_respects_max_terms(self):
        """GitHub clause is truncated to stay within API limits."""
        clause = GitHubClient._build_synonym_clause(["cli"])
        or_count = clause.count(" OR ")
        # Should not exceed _MAX_SYNONYM_QUERY_TERMS - 1 OR operators
        assert or_count <= 5

    def test_unknown_topic_returns_none(self):
        clause = GitHubClient._build_synonym_clause(["widgets"])
        assert clause is None

    def test_empty_input_returns_none(self):
        clause = GitHubClient._build_synonym_clause([])
        assert clause is None

    def test_mixed_known_and_unknown(self):
        clause = GitHubClient._build_synonym_clause(["cli", "widgets"])
        assert clause is not None
        assert "cli" in clause
        assert "widgets" not in clause

    def test_deduplication(self):
        clause = GitHubClient._build_synonym_clause(["cli", "cli"])
        assert clause is not None
        terms = clause.strip("()").split(" OR ")
        assert len(terms) == len(set(t.lower() for t in terms))

    def test_multiple_topics_merge(self):
        """Multiple topics contribute terms; _collect_topic_synonyms has all."""
        clause = GitHubClient._build_synonym_clause(["cli", "parser"])
        assert clause is not None
        assert "cli" in clause
        # Full list still used for post-validation via _collect_topic_synonyms
        syns, names = GitHubClient._collect_topic_synonyms(["cli", "parser"])
        assert "parser" in syns
        assert "AST" in syns
        assert "cli" in syns


# ── TestBugExclusion ─────────────────────────────────────────────

class TestBugExclusion:
    def test_bug_keyword_triggers_exclusions(self):
        query = ParsedQuery(raw_query="bug", keywords=["bug"])
        q = GitHubClient._build_search_query(query)
        for lbl in BUG_EXCLUSION_LABELS:
            assert f'-label:"{lbl}"' in q

    def test_bug_topic_triggers_exclusions(self):
        query = ParsedQuery(raw_query="bug", topics=["bug"])
        q = GitHubClient._build_search_query(query)
        for lbl in BUG_EXCLUSION_LABELS:
            assert f'-label:"{lbl}"' in q

    def test_no_bug_no_exclusions(self):
        query = ParsedQuery(raw_query="cli parser", topics=["cli", "parser"])
        q = GitHubClient._build_search_query(query)
        for lbl in BUG_EXCLUSION_LABELS:
            assert f'-label:"{lbl}"' not in q


# ── TestPostValidation ───────────────────────────────────────────

class TestPostValidation:
    """Test that _issue_has_topic_intent and _issue_has_bug_intent actually
    check title+body text, not repo metadata or labels (for topic)."""

    def test_topic_intent_matches_title(self):
        issue = _make_issue(1, title="Fix CLI argument parsing")
        assert GitHubClient._issue_has_topic_intent(issue, ["cli"])

    def test_topic_intent_matches_body(self):
        issue = _make_issue(1, body="The command line parser is broken")
        assert GitHubClient._issue_has_topic_intent(issue, ["command line"])

    def test_topic_intent_case_insensitive(self):
        issue = _make_issue(1, title="Fix ARGV handling")
        assert GitHubClient._issue_has_topic_intent(issue, ["argv"])

    def test_topic_intent_no_match(self):
        """An issue about CI/miri/warnings should NOT pass CLI intent."""
        issue = _make_issue(
            1,
            title="Fix miri warnings in CI",
            body="Several warnings appear when running miri in CI pipeline",
        )
        cli_synonyms = TOPIC_SYNONYMS["cli"]
        assert not GitHubClient._issue_has_topic_intent(issue, cli_synonyms)

    def test_topic_intent_repo_topics_dont_count(self):
        """Repo having topic 'cli' is NOT sufficient — text must contain it."""
        issue = _make_issue(
            1,
            title="Improve Expr formatting",
            body="The expression formatter needs better indentation",
        )
        # repo.topics includes "cli" via _make_issue default, but title+body don't
        cli_synonyms = TOPIC_SYNONYMS["cli"]
        assert not GitHubClient._issue_has_topic_intent(issue, cli_synonyms)

    def test_bug_intent_label(self):
        issue = _make_issue(1, labels=["bug"])
        assert GitHubClient._issue_has_bug_intent(issue)

    def test_bug_intent_keyword_in_title(self):
        issue = _make_issue(1, title="Fix panic in parser")
        assert GitHubClient._issue_has_bug_intent(issue)

    def test_bug_intent_keyword_in_body(self):
        issue = _make_issue(1, body="This causes a crash on empty input")
        assert GitHubClient._issue_has_bug_intent(issue)

    def test_bug_intent_error_keyword(self):
        issue = _make_issue(1, body="error: cannot find module")
        assert GitHubClient._issue_has_bug_intent(issue)

    def test_bug_intent_no_match(self):
        """Enhancement issue with no bug indicators should fail."""
        issue = _make_issue(
            1,
            title="Add new serialization format",
            body="We should support TOML configuration files",
            labels=["enhancement"],
        )
        assert not GitHubClient._issue_has_bug_intent(issue)


# ── TestStrictQuery ──────────────────────────────────────────────

class TestStrictQuery:
    def test_synonym_clause_replaces_bare_terms(self):
        query = ParsedQuery(
            raw_query="small rust cli bug",
            languages=["rust"],
            topics=["cli"],
            keywords=["bug"],
            effort="small",
        )
        clause = GitHubClient._build_synonym_clause(query.topics)
        strict_q = GitHubClient._build_search_query(query, synonym_clause=clause)
        assert "(cli OR" in strict_q
        # "bug" keyword should still appear
        assert "bug" in strict_q

    def test_no_clause_uses_bare_terms(self):
        query = ParsedQuery(
            raw_query="small rust bug",
            languages=["rust"],
            keywords=["bug"],
        )
        q = GitHubClient._build_search_query(query)
        assert "bug" in q
        assert "OR" not in q


# ── TestCollectTopicSynonyms ─────────────────────────────────────

class TestCollectTopicSynonyms:
    def test_returns_synonyms_and_names(self):
        syns, names = GitHubClient._collect_topic_synonyms(["cli"])
        assert "cli" in syns
        assert "command line" in syns  # plain text, not quoted
        assert names == ["cli"]

    def test_unknown_topic_empty(self):
        syns, names = GitHubClient._collect_topic_synonyms(["widgets"])
        assert syns == []
        assert names == []

    def test_deduplication(self):
        syns, names = GitHubClient._collect_topic_synonyms(["cli", "cli"])
        lowers = [s.lower() for s in syns]
        assert len(lowers) == len(set(lowers))


# ── TestTwoPassMerge ─────────────────────────────────────────────

class TestTwoPassMerge:
    def _make_client(self):
        client = GitHubClient.__new__(GitHubClient)
        client._token = ""
        client._cache = MagicMock()
        client._cache.get.return_value = None
        client._client = MagicMock()
        return client

    def test_strict_only_cli_bug_issues_pass(self):
        """Only issues with CLI terms AND bug indicators in text are strict."""
        client = self._make_client()
        query = ParsedQuery(
            raw_query="rust cli bug",
            languages=["rust"],
            topics=["cli"],
            keywords=["bug"],
            effort="small",
            limit=10,
        )

        candidates = [
            _cli_bug_issue(1),    # passes both
            _cli_bug_issue(2),    # passes both
            _cli_only_issue(3),   # passes CLI, not bug
            _bug_only_issue(4),   # passes bug, not CLI
            _neither_issue(5),    # passes neither
        ]

        with patch.object(client, "_fetch_issues", return_value=candidates):
            results = client.search_issues_two_pass(query)

        labels = {i.number: lbl for i, lbl in results}

        # Issues 1,2 pass both intents → strict
        assert labels[1].startswith("strict:")
        assert labels[2].startswith("strict:")
        # Issue 3 passes CLI only → relaxed: cli-only
        assert "cli-only" in labels[3]
        # Issue 4 passes bug only → relaxed: bug-only
        assert "bug-only" in labels[4]
        # Issue 5 passes neither → not in results (or relaxed via backfill)

    def test_non_cli_issue_never_gets_strict(self):
        """The core invariant: an issue without CLI terms in title+body
        cannot be labeled strict when the user asked for 'cli'."""
        client = self._make_client()
        query = ParsedQuery(
            raw_query="rust cli bug",
            languages=["rust"],
            topics=["cli"],
            keywords=["bug"],
            limit=5,
        )

        # Simulate GitHub returning irrelevant results
        candidates = [
            _make_issue(1, title="Expr formatting improvement",
                        body="Better indentation for AST nodes"),
            _make_issue(2, title="Sync python version in shell script",
                        body="Update the CI script to use python 3.12"),
            _make_issue(3, title="Fix miri warnings",
                        body="Address warnings from miri in CI"),
        ]

        with patch.object(client, "_fetch_issues", return_value=candidates):
            results = client.search_issues_two_pass(query)

        for issue, label in results:
            assert not label.startswith("strict"), (
                f"Issue '{issue.title}' was labeled '{label}' "
                f"but has no CLI terms in title+body"
            )

    def test_strict_fills_limit_one_api_call(self):
        """When enough candidates pass both intents, only one API call."""
        client = self._make_client()
        query = ParsedQuery(
            raw_query="rust cli bug",
            languages=["rust"],
            topics=["cli"],
            keywords=["bug"],
            limit=2,
        )

        candidates = [_cli_bug_issue(1), _cli_bug_issue(2), _cli_bug_issue(3)]
        call_count = 0

        def mock_fetch(q, limit):
            nonlocal call_count
            call_count += 1
            return candidates

        with patch.object(client, "_fetch_issues", side_effect=mock_fetch):
            results = client.search_issues_two_pass(query)

        assert len(results) == 2
        assert all(lbl.startswith("strict:") for _, lbl in results)
        assert call_count == 1

    def test_partial_strict_triggers_backfill(self):
        """When strict < limit, relaxed backfill kicks in."""
        client = self._make_client()
        query = ParsedQuery(
            raw_query="rust cli bug",
            languages=["rust"],
            topics=["cli"],
            keywords=["bug"],
            limit=4,
        )

        constrained_candidates = [_cli_bug_issue(1), _neither_issue(2)]
        broad_candidates = [
            _cli_bug_issue(1),  # dup, should be skipped
            _make_issue(10, title="Some other rust issue", body="general"),
            _make_issue(11, title="Another issue", body="stuff"),
        ]

        call_count = 0

        def mock_fetch(q, limit):
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                return constrained_candidates
            return broad_candidates

        with patch.object(client, "_fetch_issues", side_effect=mock_fetch):
            results = client.search_issues_two_pass(query)

        assert call_count == 2
        # First result is strict
        assert results[0][1].startswith("strict:")
        # Subsequent results are relaxed
        has_relaxed = any(lbl.startswith("relaxed") for _, lbl in results)
        assert has_relaxed
        # No duplicate URLs
        urls = [i.html_url for i, _ in results]
        assert len(urls) == len(set(urls))

    def test_no_expandable_topics_all_relaxed(self):
        """When no topics have synonyms and no bug keyword, all relaxed."""
        client = self._make_client()
        query = ParsedQuery(
            raw_query="rust widgets",
            languages=["rust"],
            topics=["widgets"],
            limit=2,
        )

        issues = [_make_issue(1), _make_issue(2)]

        with patch.object(client, "_fetch_issues", return_value=issues):
            results = client.search_issues_two_pass(query)

        assert len(results) == 2
        assert all(label == "relaxed" for _, label in results)

    def test_descriptive_labels(self):
        """Labels include intent names like 'strict: cli+bug'."""
        client = self._make_client()
        query = ParsedQuery(
            raw_query="rust cli bug",
            languages=["rust"],
            topics=["cli"],
            keywords=["bug"],
            limit=3,
        )

        candidates = [_cli_bug_issue(1), _cli_only_issue(2), _bug_only_issue(3)]

        with patch.object(client, "_fetch_issues", return_value=candidates):
            results = client.search_issues_two_pass(query)

        labels = {i.number: lbl for i, lbl in results}
        assert labels[1] == "strict: cli+bug"
        assert labels[2] == "relaxed: cli-only"
        assert labels[3] == "relaxed: bug-only"

    def test_topic_only_intent(self):
        """When query has expandable topic but no bug keyword."""
        client = self._make_client()
        query = ParsedQuery(
            raw_query="rust cli",
            languages=["rust"],
            topics=["cli"],
            limit=3,
        )

        candidates = [
            _make_issue(1, title="Fix CLI flag parsing", body="The --verbose flag"),
            _make_issue(2, title="Improve formatting", body="Better indentation"),
        ]

        with patch.object(client, "_fetch_issues", return_value=candidates):
            results = client.search_issues_two_pass(query)

        labels = {i.number: lbl for i, lbl in results}
        assert labels[1] == "strict: cli"
        # Issue 2 has no CLI terms → not strict
        assert 2 not in labels or not labels.get(2, "").startswith("strict")


# ── TestFormatterBadge ───────────────────────────────────────────

class TestFormatterBadge:
    def _scored(self, retrieval_pass: str, sample_issue: Issue) -> ScoredIssue:
        return ScoredIssue(
            issue=sample_issue,
            score=ScoreBreakdown(0.8, 0.7, 0.6, 0.5, 0.5),
            estimated_effort="small",
            retrieval_pass=retrieval_pass,
            reasons=["Test reason"],
        )

    def test_cli_shows_strict_badge(self, sample_issue):
        scored = self._scored("strict: cli+bug", sample_issue)
        output = format_cli([scored])
        assert "[strict: cli+bug]" in output

    def test_cli_shows_relaxed_badge(self, sample_issue):
        scored = self._scored("relaxed: cli-only", sample_issue)
        output = format_cli([scored])
        assert "[relaxed: cli-only]" in output

    def test_json_includes_retrieval_pass(self, sample_issue):
        scored = self._scored("strict: cli+bug", sample_issue)
        output = format_json([scored])
        data = json.loads(output)
        assert data[0]["retrieval_pass"] == "strict: cli+bug"

    def test_json_relaxed_retrieval_pass(self, sample_issue):
        scored = self._scored("relaxed: bug-only", sample_issue)
        output = format_json([scored])
        data = json.loads(output)
        assert data[0]["retrieval_pass"] == "relaxed: bug-only"

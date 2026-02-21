"""Shared test fixtures."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from issuehunt.models import Issue, ParsedQuery, RepoMeta


@pytest.fixture()
def sample_repo() -> RepoMeta:
    return RepoMeta(
        full_name="owner/repo",
        stars=500,
        forks=50,
        pushed_at=datetime(2026, 2, 15, tzinfo=timezone.utc),
        archived=False,
        language="rust",
        topics=["cli", "parser"],
        has_readme=True,
        has_contributing=True,
        has_ci=True,
    )


@pytest.fixture()
def sample_issue(sample_repo: RepoMeta) -> Issue:
    return Issue(
        number=42,
        title="Fix panic in parser when input is malformed",
        body=(
            "Steps to reproduce:\n"
            "1. Run the parser with empty input\n"
            "2. Observe panic at src/parser.rs:123\n\n"
            "Stack trace:\n"
            "thread 'main' panicked at 'index out of bounds'\n"
        ),
        html_url="https://github.com/owner/repo/issues/42",
        labels=["bug", "good first issue"],
        comments_count=3,
        created_at=datetime(2026, 2, 10, tzinfo=timezone.utc),
        updated_at=datetime(2026, 2, 18, tzinfo=timezone.utc),
        repo=sample_repo,
    )


@pytest.fixture()
def sample_query() -> ParsedQuery:
    return ParsedQuery(
        raw_query="small rust security bug I can fix this weekend",
        languages=["rust"],
        topics=["security"],
        effort="small",
        time_budget_hours=16.0,
        keywords=["bug"],
    )


@pytest.fixture()
def bare_repo() -> RepoMeta:
    """A minimal repo with no contributing guide, no CI, low stars."""
    return RepoMeta(
        full_name="nobody/bare",
        stars=5,
        forks=0,
        pushed_at=datetime(2025, 6, 1, tzinfo=timezone.utc),
        archived=False,
        language="python",
        topics=[],
        has_readme=False,
        has_contributing=False,
        has_ci=False,
    )


@pytest.fixture()
def bare_issue(bare_repo: RepoMeta) -> Issue:
    return Issue(
        number=1,
        title="Something is broken",
        body="It doesn't work.",
        html_url="https://github.com/nobody/bare/issues/1",
        labels=[],
        comments_count=0,
        created_at=datetime(2025, 6, 1, tzinfo=timezone.utc),
        updated_at=datetime(2025, 6, 1, tzinfo=timezone.utc),
        repo=bare_repo,
    )

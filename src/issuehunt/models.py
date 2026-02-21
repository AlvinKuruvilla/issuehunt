"""Data models for issuehunt.

All shared dataclasses live here so every module speaks the same vocabulary.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime


@dataclass
class ParsedQuery:
    """Structured representation of a user's natural-language query."""

    raw_query: str
    languages: list[str] = field(default_factory=list)
    topics: list[str] = field(default_factory=list)
    effort: str | None = None  # trivial, small, medium, large
    time_budget_hours: float | None = None
    time_budget_source: str | None = None  # "explicit" | "effort" | None
    keywords: list[str] = field(default_factory=list)
    min_stars: int | None = None
    max_stars: int | None = None
    exclude_archived: bool = True
    limit: int = 10


@dataclass
class RepoMeta:
    """Metadata about a GitHub repository relevant to scoring."""

    full_name: str
    stars: int
    forks: int
    pushed_at: datetime | None
    archived: bool
    language: str | None
    topics: list[str] = field(default_factory=list)
    has_readme: bool = False
    has_contributing: bool = False
    has_ci: bool = False


@dataclass
class Issue:
    """A GitHub issue with its associated repo metadata."""

    number: int
    title: str
    body: str
    html_url: str
    labels: list[str] = field(default_factory=list)
    comments_count: int = 0
    created_at: datetime | None = None
    updated_at: datetime | None = None
    repo: RepoMeta | None = None


@dataclass
class ScoreBreakdown:
    """Individual sub-scores that compose the final ranking."""

    relevance: float = 0.0       # 0-1
    activity: float = 0.0        # 0-1
    feasibility: float = 0.0     # 0-1
    maintainability: float = 0.0  # 0-1
    contribution: float = 0.0    # 0-1
    effort_fit: float = 1.0      # 0.3-1.0 multiplier (1.0 = within budget)

    @property
    def base_total(self) -> float:
        """Weighted sum before effort-fit multiplier (0-1)."""
        return (
            0.30 * self.relevance
            + 0.25 * self.activity
            + 0.20 * self.feasibility
            + 0.15 * self.maintainability
            + 0.10 * self.contribution
        )

    @property
    def total(self) -> float:
        """Final score: base * effort_fit (0-1)."""
        return self.base_total * self.effort_fit

    @property
    def display_score(self) -> float:
        """Score on a 0-10 scale, rounded to one decimal."""
        return round(self.total * 10, 1)


@dataclass
class ScoredIssue:
    """An issue with its computed score and explanation."""

    issue: Issue
    score: ScoreBreakdown
    estimated_effort: str = "unknown"  # trivial, small, medium, large
    retrieval_pass: str = "strict"  # "strict" | "relaxed"
    reasons: list[str] = field(default_factory=list)

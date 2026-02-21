"""Scoring engine for ranking GitHub issues.

Computes five sub-scores (each 0-1), combines them with fixed weights,
applies an effort-fit multiplier when the user specified a scope constraint,
and attaches human-readable reasons explaining why an issue ranked well.

Score = (0.30*Relevance + 0.25*Activity + 0.20*Feasibility
         + 0.15*Maintainability + 0.10*ContributionLikelihood)
        * effort_fit
"""

from __future__ import annotations

import math
import re
from datetime import datetime, timezone

from issuehunt.models import Issue, ParsedQuery, ScoreBreakdown, ScoredIssue

# ── Effort estimation heuristics ────────────────────────────────
_EFFORT_THRESHOLDS = {
    "trivial": 2.0,    # hours
    "small": 8.0,
    "medium": 24.0,
    "large": 80.0,
}

# Generic terms that match too broadly for topic/keyword relevance.
# These are still searched via the GitHub API but should not inflate scores.
_GENERIC_TERMS: set[str] = {
    "cli", "bug", "issue", "fix", "error", "support", "test", "docs",
}

# Labels that signal an issue is unlikely to accept contributions soon.
_NEGATIVE_LABELS: set[str] = {
    "needs-info", "needs info", "waiting-on-author", "blocked", "stale",
    "wontfix", "won't fix", "duplicate", "invalid",
}

# Keywords in title/body that suggest large scope.
_SCOPE_ESCALATION_RE = re.compile(
    r"(support\s+\w+\s+platform|windows\s+support|multi.?thread|"
    r"breaking\s+change|api\s+change|rfc|design\s+proposal|"
    r"needs\s+investigation|unknown\s+cause|intermittent)",
    re.IGNORECASE,
)


def score_issues(
    issues: list[Issue], query: ParsedQuery
) -> list[ScoredIssue]:
    """Score and rank a list of issues against the parsed query."""
    scored = [_score_one(issue, query) for issue in issues]
    scored.sort(key=lambda s: s.score.total, reverse=True)
    return scored


def _score_one(issue: Issue, query: ParsedQuery) -> ScoredIssue:
    reasons: list[str] = []
    effort = _estimate_effort(issue)

    # Compute effort-fit multiplier *before* building breakdown so we
    # can store it and show it in --explain output.
    effort_fit = _effort_fit(effort, query, reasons)

    breakdown = ScoreBreakdown(
        relevance=_relevance(issue, query, reasons),
        activity=_activity(issue, reasons),
        feasibility=_feasibility(issue, query, reasons),
        maintainability=_maintainability(issue, reasons),
        contribution=_contribution_likelihood(issue, reasons),
        effort_fit=effort_fit,
    )
    return ScoredIssue(
        issue=issue, score=breakdown, estimated_effort=effort, reasons=reasons
    )


# ── Effort-fit multiplier ───────────────────────────────────────

def _effort_fit(effort: str, query: ParsedQuery, reasons: list[str]) -> float:
    """Return a multiplier that crushes over-scoped results.

    Uses a square-root curve so large overscope drops harder than linear.
    Floor depends on how the time budget was set:
      - effort-inferred trivial/small: 0.15 (strictest — user means "small")
      - effort-inferred medium:        0.22
      - explicit time keyword/flag:    0.30 (some flexibility implied)
    """
    if query.time_budget_hours is None:
        return 1.0

    est_hours = _effort_to_hours(effort)
    if est_hours <= query.time_budget_hours:
        return 1.0

    # Square-root curve: drops harder for big overscope
    ratio = query.time_budget_hours / est_hours  # 0 < ratio < 1
    fit = ratio ** 0.5  # sqrt makes it harsher than linear

    # Floor depends on budget source and effort level
    if query.time_budget_source == "explicit":
        floor = 0.30
    elif query.effort in ("trivial", "small"):
        floor = 0.15
    elif query.effort == "medium":
        floor = 0.22
    else:
        floor = 0.30

    result = floor + (1.0 - floor) * fit
    result = max(floor, min(1.0, result))

    if result < 0.9:
        reasons.append(
            f"Over-scope penalty ({effort} ~{est_hours:.0f}h vs {query.time_budget_hours:.0f}h budget)"
        )
    return result


# ── 1. Relevance (weight 0.30) ──────────────────────────────────

def _relevance(issue: Issue, query: ParsedQuery, reasons: list[str]) -> float:
    """Language match (0.4) + topic overlap (0.3) + keyword overlap (0.3).

    Language match uses only the repo's primary language (not topics).
    Generic terms (bug, cli, etc.) are excluded from topic/keyword matching
    to prevent inflated scores.

    When *nothing specific* matches (only language + generic topic credit),
    the generic topic weight drops from 0.3 to 0.1 and the total is capped
    at 0.45.  This prevents meaningless inflation (e.g. "cli" adding +0.09
    to every result) that creates artificial ties.
    """
    lang_score = 0.0
    topic_score = 0.0
    keyword_score = 0.0
    has_specific_match = False

    # Language match — repo primary language only
    if query.languages and issue.repo:
        repo_lang = (issue.repo.language or "").lower()
        for lang in query.languages:
            if lang == repo_lang:
                lang_score = 1.0
                reasons.append(f"{lang.capitalize()} language match")
                break

    # Topic overlap — fraction of *specific* query topics found in issue/repo
    if query.topics:
        searchable = _searchable_text(issue)
        specific = [t for t in query.topics if t not in _GENERIC_TERMS]
        generic = [t for t in query.topics if t in _GENERIC_TERMS]

        specific_matched = [t for t in specific if t in searchable]
        generic_matched = [t for t in generic if t in searchable]

        if specific_matched:
            has_specific_match = True

        if specific:
            topic_score = len(specific_matched) / len(specific)
        elif generic_matched:
            # All topics are generic — give partial credit only
            topic_score = 0.3 * len(generic_matched) / len(generic)

        # Only surface generic matches in reasons when specific matches exist too
        if specific_matched:
            reasons.append(f"Topic match: {', '.join(specific_matched)}")
        elif generic_matched and not specific:
            # All query topics were generic; mention but downplay
            reasons.append(f"Generic topic match: {', '.join(generic_matched)}")

    # Keyword overlap — fraction of *specific* query keywords found
    if query.keywords:
        searchable = _searchable_text(issue)
        specific_kw = [k for k in query.keywords if k not in _GENERIC_TERMS]
        if specific_kw:
            matched = [k for k in specific_kw if k in searchable]
            keyword_score = len(matched) / len(specific_kw) if specific_kw else 0.0
            if matched:
                has_specific_match = True

    # When nothing specific matched, reduce generic topic weight and cap total.
    # Prevents "language + generic" from inflating all results equally.
    if not has_specific_match:
        return min(0.4 * lang_score + 0.1 * topic_score + 0.3 * keyword_score, 0.45)

    return 0.4 * lang_score + 0.3 * topic_score + 0.3 * keyword_score


# ── 2. Activity (weight 0.25) ───────────────────────────────────

def _activity(issue: Issue, reasons: list[str]) -> float:
    """Issue freshness (0.4) + repo freshness (0.4) + comment velocity (0.2)."""
    now = datetime.now(timezone.utc)

    # Issue freshness — exponential decay, half-life ~62 days
    issue_fresh = 0.0
    if issue.updated_at:
        days_old = max((now - issue.updated_at).total_seconds() / 86400, 0)
        issue_fresh = math.exp(-0.693 * days_old / 62)
        if days_old < 7:
            reasons.append(f"Issue updated {int(days_old)}d ago")

    # Repo freshness — exponential decay, half-life ~125 days
    repo_fresh = 0.0
    if issue.repo and issue.repo.pushed_at:
        days_old = max((now - issue.repo.pushed_at).total_seconds() / 86400, 0)
        repo_fresh = math.exp(-0.693 * days_old / 125)
        if days_old < 14:
            reasons.append(f"Active repo (last push {int(days_old)}d ago)")

    # Comment velocity — normalized (cap at 20 comments)
    velocity = min(issue.comments_count / 20.0, 1.0) if issue.comments_count else 0.0

    return 0.4 * issue_fresh + 0.4 * repo_fresh + 0.2 * velocity


# ── 3. Feasibility (weight 0.20) ────────────────────────────────

def _feasibility(issue: Issue, query: ParsedQuery, reasons: list[str]) -> float:
    """Heuristic estimate of how approachable the issue is."""
    score = 0.5  # baseline

    body = issue.body or ""
    body_lower = body.lower()
    title_lower = issue.title.lower()

    # ── Easier signals ──
    if len(body) < 500:
        score += 0.1

    if re.search(r"(steps to reproduce|how to reproduce|reproduction)", body_lower):
        score += 0.1
        reasons.append("Includes reproduction steps")

    if re.search(r"(traceback|stack trace|panic|error:|exception)", body_lower):
        score += 0.05
        reasons.append("Contains error/stack trace")

    if re.search(r"\b\w+\.(rs|py|js|ts|go|java|rb|cpp|c|h)\b", body_lower):
        score += 0.05
        reasons.append("Mentions specific files")

    labels_lower = [lbl.lower() for lbl in issue.labels]
    if "good first issue" in labels_lower:
        score += 0.1
        reasons.append('Labeled "good first issue"')
    elif "help wanted" in labels_lower:
        score += 0.05

    # ── Harder signals ──
    if re.search(r"(refactor|rewrite|architecture|redesign)", body_lower):
        score -= 0.15

    if issue.comments_count > 15:
        score -= 0.1

    # Feature request / RFC signals → bump effort
    if "feature" in labels_lower or title_lower.startswith("[feature"):
        score -= 0.1

    # Scope escalation keywords in body
    if _SCOPE_ESCALATION_RE.search(body_lower) or _SCOPE_ESCALATION_RE.search(title_lower):
        score -= 0.1

    return max(0.0, min(1.0, score))


# ── 4. Maintainability (weight 0.15) ────────────────────────────

def _maintainability(issue: Issue, reasons: list[str]) -> float:
    """How well-maintained the repository is."""
    score = 0.5  # baseline
    repo = issue.repo
    if not repo:
        return score

    # Stars on log scale (cap contribution at 0.2)
    if repo.stars > 0:
        star_boost = min(math.log10(repo.stars) / 5.0, 1.0) * 0.2
        score += star_boost

    # CI presence
    if repo.has_ci:
        score += 0.1
        reasons.append("Has CI/CD")

    # README presence
    if repo.has_readme:
        score += 0.05

    # Dormancy penalty
    if repo.pushed_at:
        now = datetime.now(timezone.utc)
        months_since = (now - repo.pushed_at).total_seconds() / (86400 * 30)
        if months_since > 6:
            score -= 0.2
        elif months_since > 3:
            score -= 0.1

    return max(0.0, min(1.0, score))


# ── 5. Contribution Likelihood (weight 0.10) ────────────────────

def _contribution_likelihood(issue: Issue, reasons: list[str]) -> float:
    """Likelihood that a contribution will be accepted."""
    score = 0.5  # baseline
    repo = issue.repo

    if repo:
        if repo.has_contributing:
            score += 0.25
            reasons.append("Has CONTRIBUTING.md")

    # Penalize labels that signal the issue isn't ready for contributions
    labels_lower = {lbl.lower() for lbl in issue.labels}
    blocked = labels_lower & _NEGATIVE_LABELS
    if blocked:
        score -= min(0.4, 0.2 * len(blocked))
        reasons.append(f"Blocked/stale label: {', '.join(blocked)}")

    # Comment count as discussion proxy — honest labeling
    if 1 <= issue.comments_count <= 10:
        score += 0.1
        reasons.append(f"Active discussion ({issue.comments_count} comments)")
    elif issue.comments_count > 10:
        score += 0.05

    return max(0.0, min(1.0, score))


# ── Helpers ─────────────────────────────────────────────────────

def _searchable_text(issue: Issue) -> str:
    """Combine issue and repo text into one lowercase searchable string."""
    parts = [issue.title, issue.body]
    parts.extend(issue.labels)
    if issue.repo:
        parts.extend(issue.repo.topics)
        if issue.repo.language:
            parts.append(issue.repo.language)
    return " ".join(parts).lower()


def _estimate_effort(issue: Issue) -> str:
    """Rough effort estimate based on body length, comments, labels, and keywords."""
    body = issue.body or ""
    body_len = len(body)
    body_lower = body.lower()
    title_lower = issue.title.lower()
    comments = issue.comments_count
    labels_lower = {lbl.lower() for lbl in issue.labels}

    # Start with a numeric score, then bucket
    points = 0

    # Body length
    if body_len > 2000:
        points += 3
    elif body_len > 800:
        points += 2
    elif body_len > 300:
        points += 1

    # Comment count
    if comments > 20:
        points += 3
    elif comments > 10:
        points += 2
    elif comments > 5:
        points += 1

    # Label-based escalation
    if "feature" in labels_lower or any("feature" in l for l in labels_lower):
        points += 1
    if "enhancement" in labels_lower:
        points += 1

    # Keyword-based escalation
    if _SCOPE_ESCALATION_RE.search(body_lower) or _SCOPE_ESCALATION_RE.search(title_lower):
        points += 2
    if re.search(r"(refactor|rewrite|architecture|redesign)", body_lower):
        points += 2

    # Simplicity signals (reduce points)
    if re.search(r"(traceback|stack trace|panic|error:)", body_lower):
        points -= 1
    if re.search(r"(steps to reproduce|how to reproduce)", body_lower):
        points -= 1
    if re.search(r"\b\w+\.(rs|py|js|ts|go|java|rb|cpp|c|h)\b", body_lower):
        points -= 1
    if "good first issue" in labels_lower:
        points -= 2

    # Bucket
    if points <= 0:
        bucket = "trivial"
    elif points <= 2:
        bucket = "small"
    elif points <= 5:
        bucket = "medium"
    else:
        bucket = "large"

    # Sanity: feature/enhancement requests are never trivial
    if bucket == "trivial" and (
        "feature" in labels_lower or "enhancement" in labels_lower
    ):
        bucket = "small"

    return bucket


def _effort_to_hours(effort: str) -> float:
    """Convert effort label to estimated hours."""
    return _EFFORT_THRESHOLDS.get(effort, 8.0)

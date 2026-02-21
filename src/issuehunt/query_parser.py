"""Rule-based natural language query parser.

Converts a free-text query like "small rust security bug I can fix this weekend"
into a structured ParsedQuery with languages, topics, effort level, time budget,
and extracted keywords.
"""

from __future__ import annotations

from issuehunt.models import ParsedQuery

# ── Language map ────────────────────────────────────────────────
# Aliases → canonical name.  Keys must be lowercase.
LANGUAGE_ALIASES: dict[str, str] = {
    "python": "python",
    "py": "python",
    "javascript": "javascript",
    "js": "javascript",
    "typescript": "typescript",
    "ts": "typescript",
    "rust": "rust",
    "go": "go",
    "golang": "go",
    "java": "java",
    "kotlin": "kotlin",
    "swift": "swift",
    "ruby": "ruby",
    "rb": "ruby",
    "c": "c",
    "cpp": "cpp",
    "c++": "cpp",
    "csharp": "csharp",
    "c#": "csharp",
    "php": "php",
    "scala": "scala",
    "elixir": "elixir",
    "haskell": "haskell",
    "lua": "lua",
    "dart": "dart",
    "zig": "zig",
    "nim": "nim",
    "ocaml": "ocaml",
    "r": "r",
    "shell": "shell",
    "bash": "shell",
}

# ── Effort map ──────────────────────────────────────────────────
# Keywords that hint at effort size.
EFFORT_KEYWORDS: dict[str, str] = {
    "trivial": "trivial",
    "tiny": "trivial",
    "quick": "trivial",
    "small": "small",
    "easy": "small",
    "simple": "small",
    "beginner": "small",
    "starter": "small",
    "medium": "medium",
    "moderate": "medium",
    "large": "large",
    "big": "large",
    "complex": "large",
    "hard": "large",
}

# ── Time budget map ─────────────────────────────────────────────
# Keyword → hours float.
TIME_KEYWORDS: dict[str, float] = {
    "1h": 1.0,
    "2h": 2.0,
    "4h": 4.0,
    "8h": 8.0,
    "hour": 2.0,
    "evening": 4.0,
    "afternoon": 4.0,
    "day": 8.0,
    "weekend": 16.0,
    "week": 40.0,
}

# ── Topic keywords ──────────────────────────────────────────────
TOPIC_KEYWORDS: set[str] = {
    "security",
    "auth",
    "authentication",
    "authorization",
    "crypto",
    "cli",
    "parser",
    "parsing",
    "api",
    "rest",
    "graphql",
    "database",
    "db",
    "sql",
    "web",
    "frontend",
    "backend",
    "network",
    "networking",
    "testing",
    "test",
    "docs",
    "documentation",
    "performance",
    "perf",
    "concurrency",
    "async",
    "ui",
    "ux",
}

# ── Stop words (stripped before keyword extraction) ─────────────
STOP_WORDS: set[str] = {
    "a", "an", "the", "i", "me", "my", "we", "our",
    "is", "am", "are", "was", "were", "be", "been",
    "do", "does", "did", "will", "would", "could", "should",
    "can", "may", "might", "shall",
    "have", "has", "had", "having",
    "in", "on", "at", "to", "for", "of", "with", "by",
    "from", "up", "about", "into", "through", "during",
    "and", "but", "or", "nor", "not", "no", "so", "if",
    "that", "this", "these", "those", "it", "its",
    "what", "which", "who", "whom", "where", "when", "how",
    "than", "then", "just", "only", "also", "very",
    "some", "any", "all", "each", "every",
    "fix", "find", "want", "need", "looking",
}


def parse_query(raw: str) -> ParsedQuery:
    """Parse a natural-language query into structured fields.

    The parser tokenizes the input and matches tokens against keyword maps
    for languages, effort levels, time budgets, and topics.  Remaining
    tokens (after stop-word removal) become free-form keywords used for
    relevance matching.
    """
    tokens = raw.lower().split()
    languages: list[str] = []
    topics: list[str] = []
    effort: str | None = None
    time_budget: float | None = None
    time_budget_source: str | None = None
    keywords: list[str] = []

    for token in tokens:
        # Strip common punctuation
        clean = token.strip(",.;:!?\"'()[]{}").lower()
        if not clean:
            continue

        if clean in LANGUAGE_ALIASES:
            lang = LANGUAGE_ALIASES[clean]
            if lang not in languages:
                languages.append(lang)
        elif clean in EFFORT_KEYWORDS and effort is None:
            effort = EFFORT_KEYWORDS[clean]
        elif clean in TIME_KEYWORDS and time_budget is None:
            time_budget = TIME_KEYWORDS[clean]
            time_budget_source = "explicit"
        elif clean in TOPIC_KEYWORDS:
            if clean not in topics:
                topics.append(clean)
        elif clean not in STOP_WORDS and len(clean) > 1:
            keywords.append(clean)

    # Infer time budget from effort if no explicit time keyword was given.
    # "small" should actually constrain results even without "weekend" or "2h".
    # "large" gets no constraint — saying "large" means you're open to big tasks.
    if time_budget is None and effort is not None and effort != "large":
        time_budget = _EFFORT_TO_HOURS.get(effort)
        time_budget_source = "effort"

    return ParsedQuery(
        raw_query=raw,
        languages=languages,
        topics=topics,
        effort=effort,
        time_budget_hours=time_budget,
        time_budget_source=time_budget_source,
        keywords=keywords,
    )


# Maps effort labels to implicit time budgets (hours).
_EFFORT_TO_HOURS: dict[str, float] = {
    "trivial": 2.0,
    "small": 8.0,
    "medium": 24.0,
    "large": 80.0,
}


def merge_cli_flags(
    query: ParsedQuery,
    *,
    lang: str | None = None,
    topics: str | None = None,
    time: str | None = None,
    min_stars: int | None = None,
    max_stars: int | None = None,
    exclude_archived: bool = True,
    limit: int = 10,
) -> ParsedQuery:
    """Overlay CLI flags onto a parsed query.

    Flags take precedence: if --lang is specified, it replaces any
    languages detected from the natural-language query.
    """
    if lang:
        parsed_langs: list[str] = []
        for l in lang.split(","):
            l = l.strip().lower()
            canonical = LANGUAGE_ALIASES.get(l, l)
            if canonical not in parsed_langs:
                parsed_langs.append(canonical)
        query.languages = parsed_langs

    if topics:
        parsed_topics = [t.strip().lower() for t in topics.split(",")]
        query.topics = parsed_topics

    if time:
        time_lower = time.strip().lower()
        if time_lower in TIME_KEYWORDS:
            query.time_budget_hours = TIME_KEYWORDS[time_lower]
            query.time_budget_source = "explicit"

    if min_stars is not None:
        query.min_stars = min_stars
    if max_stars is not None:
        query.max_stars = max_stars

    query.exclude_archived = exclude_archived
    query.limit = limit

    return query

"""GitHub API client with caching.

Handles issue search, repo metadata, community profile, and CI detection.
All responses are cached via the SQLite cache to stay within rate limits.
"""

from __future__ import annotations

import os
from datetime import datetime, timezone

import httpx

from issuehunt.cache import REPO_TTL, SEARCH_TTL, Cache
from issuehunt.models import Issue, ParsedQuery, RepoMeta

GITHUB_API = "https://api.github.com"

# Topic → synonyms (plain text).  Multi-word phrases are quoted only when
# building the GitHub search clause; the raw list is used for post-validation.
TOPIC_SYNONYMS: dict[str, list[str]] = {
    "cli": [
        "cli", "command line", "command-line", "argv",
        "subcommand", "stdin", "stdout", "stderr", "exit code",
        "clap", "--help", "--version",
    ],
    "api": ["api", "REST", "endpoint", "graphql", "openapi"],
    "security": [
        "security", "vulnerability", "CVE", "auth", "authentication",
        "authorization",
    ],
    "database": ["database", "sql", "postgres", "mysql", "sqlite", "mongodb"],
    "parser": ["parser", "parsing", "AST", "lexer", "tokenizer", "grammar"],
}

# Keywords in title/body (or label:bug) that confirm bug intent.
BUG_INDICATORS: list[str] = ["bug", "panic", "error", "crash"]

# Labels to exclude when the query mentions "bug".
BUG_EXCLUSION_LABELS: list[str] = ["enhancement", "feature", "proposal"]

# GitHub search rejects queries with too many OR operators.
# The first N terms from each topic go into the GitHub query;
# the full list is still used for post-validation on title+body.
_MAX_SYNONYM_QUERY_TERMS = 5


class GitHubClient:
    """Thin wrapper around the GitHub REST API with cache integration."""

    def __init__(self, token: str | None = None, cache: Cache | None = None) -> None:
        self._token = token or os.environ.get("GITHUB_TOKEN", "")
        self._cache = cache or Cache()
        headers: dict[str, str] = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        self._client = httpx.Client(
            base_url=GITHUB_API, headers=headers, timeout=30.0
        )

    # ── Issue search ────────────────────────────────────────────

    def search_issues(self, query: ParsedQuery) -> list[Issue]:
        """Search GitHub issues and enrich each with repo metadata."""
        q = self._build_search_query(query)
        return self._fetch_issues(q, query.limit)

    def search_issues_two_pass(
        self, query: ParsedQuery
    ) -> list[tuple[Issue, str]]:
        """Two-pass retrieval with post-validation on title+body.

        Every candidate is checked for actual intent matches in its text.
        Only issues that satisfy ALL active intents earn ``strict``; partial
        matches get graduated ``relaxed`` labels.

        Returns ``[(Issue, pass_label), ...]`` with labels like
        ``"strict: cli+bug"``, ``"relaxed: cli-only"``, ``"relaxed: bug-only"``,
        or ``"relaxed"``.
        """
        limit = query.limit

        # ── Detect intents ───────────────────────────────────
        topic_synonyms, expandable_names = self._collect_topic_synonyms(
            query.topics
        )
        bug_intent = "bug" in {t.lower() for t in query.topics + query.keywords}
        has_topic = bool(topic_synonyms)

        # No enforceable intents → single broad fetch, all relaxed
        if not has_topic and not bug_intent:
            q = self._build_search_query(query)
            return [(i, "relaxed") for i in self._fetch_issues(q, limit)]

        # ── Build pass labels ────────────────────────────────
        topic_tag = "+".join(expandable_names)
        if has_topic and bug_intent:
            strict_label = f"strict: {topic_tag}+bug"
            relax_topic_label = f"relaxed: {topic_tag}-only"
            relax_bug_label = "relaxed: bug-only"
        elif has_topic:
            strict_label = f"strict: {topic_tag}"
            relax_topic_label = ""
            relax_bug_label = ""
        else:
            strict_label = "strict: bug"
            relax_topic_label = ""
            relax_bug_label = ""

        # ── Fetch candidates (over-fetch to survive filtering) ─
        synonym_clause = (
            self._build_synonym_clause(query.topics) if has_topic else None
        )
        constrained_q = self._build_search_query(
            query, synonym_clause=synonym_clause
        )
        fetch_count = min(limit * 3, 100)
        candidates = self._fetch_issues(constrained_q, fetch_count)

        # ── Post-validate & classify ─────────────────────────
        strict: list[tuple[Issue, str]] = []
        topic_only: list[tuple[Issue, str]] = []
        bug_only: list[tuple[Issue, str]] = []

        for issue in candidates:
            if has_topic and bug_intent:
                t_ok = self._issue_has_topic_intent(issue, topic_synonyms)
                b_ok = self._issue_has_bug_intent(issue)
                if t_ok and b_ok:
                    strict.append((issue, strict_label))
                elif t_ok:
                    topic_only.append((issue, relax_topic_label))
                elif b_ok:
                    bug_only.append((issue, relax_bug_label))
            elif has_topic:
                if self._issue_has_topic_intent(issue, topic_synonyms):
                    strict.append((issue, strict_label))
            else:  # bug_intent only
                if self._issue_has_bug_intent(issue):
                    strict.append((issue, strict_label))

        # ── Assemble: strict → topic-only → bug-only → broad ─
        results: list[tuple[Issue, str]] = list(strict[:limit])

        for bucket in (topic_only, bug_only):
            for item in bucket:
                if len(results) >= limit:
                    break
                results.append(item)

        # Broad backfill (only when constrained query differed from broad)
        if len(results) < limit and synonym_clause is not None:
            broad_q = self._build_search_query(query)
            broad_issues = self._fetch_issues(broad_q, limit)
            seen_urls = {i.html_url for i, _ in results}
            for issue in broad_issues:
                if len(results) >= limit:
                    break
                if issue.html_url not in seen_urls:
                    seen_urls.add(issue.html_url)
                    results.append((issue, "relaxed"))

        return results[:limit]

    # ── Intent validation ────────────────────────────────────────

    @staticmethod
    def _collect_topic_synonyms(
        topics: list[str],
    ) -> tuple[list[str], list[str]]:
        """Return (deduped_synonyms, expandable_topic_names) for *topics*."""
        all_terms: list[str] = []
        names: list[str] = []
        for topic in topics:
            key = topic.lower()
            if key in TOPIC_SYNONYMS:
                all_terms.extend(TOPIC_SYNONYMS[key])
                names.append(key)
        seen: set[str] = set()
        deduped: list[str] = []
        for term in all_terms:
            low = term.lower()
            if low not in seen:
                seen.add(low)
                deduped.append(term)
        return deduped, names

    @staticmethod
    def _issue_has_topic_intent(issue: Issue, synonyms: list[str]) -> bool:
        """True if at least one synonym appears in issue title+body."""
        text = (issue.title + " " + (issue.body or "")).lower()
        return any(s.lower() in text for s in synonyms)

    @staticmethod
    def _issue_has_bug_intent(issue: Issue) -> bool:
        """True if issue has label:bug or a bug keyword in title+body."""
        if any(lbl.lower() == "bug" for lbl in issue.labels):
            return True
        text = (issue.title + " " + (issue.body or "")).lower()
        return any(term in text for term in BUG_INDICATORS)

    def _fetch_issues(self, q: str, limit: int) -> list[Issue]:
        """Execute a GitHub issue search query and enrich with repo metadata."""
        cache_key = f"search:{q}:{limit}"

        cached = self._cache.get(cache_key)
        if cached is not None:
            return self._deserialize_issues(cached)

        params = {"q": q, "sort": "updated", "order": "desc", "per_page": limit}
        resp = self._client.get("/search/issues", params=params)
        resp.raise_for_status()
        data = resp.json()

        issues: list[Issue] = []
        for item in data.get("items", []):
            repo_full = self._extract_repo_name(item["html_url"])
            repo_meta = self.get_repo_meta(repo_full) if repo_full else None

            issue = Issue(
                number=item["number"],
                title=item["title"],
                body=item.get("body") or "",
                html_url=item["html_url"],
                labels=[lbl["name"] for lbl in item.get("labels", [])],
                comments_count=item.get("comments", 0),
                created_at=_parse_dt(item.get("created_at")),
                updated_at=_parse_dt(item.get("updated_at")),
                repo=repo_meta,
            )
            issues.append(issue)

        self._cache.set(cache_key, self._serialize_issues(issues), ttl=SEARCH_TTL)
        return issues

    # ── Repo metadata ───────────────────────────────────────────

    def get_repo_meta(self, full_name: str) -> RepoMeta:
        """Fetch repo metadata, community profile, and CI presence."""
        cache_key = f"repo:{full_name}"
        cached = self._cache.get(cache_key)
        if cached is not None:
            return self._deserialize_repo(cached)

        resp = self._client.get(f"/repos/{full_name}")
        resp.raise_for_status()
        repo = resp.json()

        community = self._get_community_profile(full_name)
        has_ci = self._check_ci(full_name)

        meta = RepoMeta(
            full_name=full_name,
            stars=repo.get("stargazers_count", 0),
            forks=repo.get("forks_count", 0),
            pushed_at=_parse_dt(repo.get("pushed_at")),
            archived=repo.get("archived", False),
            language=repo.get("language"),
            topics=repo.get("topics", []),
            has_readme=community.get("has_readme", False),
            has_contributing=community.get("has_contributing", False),
            has_ci=has_ci,
        )

        self._cache.set(cache_key, self._serialize_repo(meta), ttl=REPO_TTL)
        return meta

    # ── Community profile ───────────────────────────────────────

    def _get_community_profile(self, full_name: str) -> dict:
        cache_key = f"community:{full_name}"
        cached = self._cache.get(cache_key)
        if cached is not None:
            return cached

        try:
            resp = self._client.get(f"/repos/{full_name}/community/profile")
            resp.raise_for_status()
            data = resp.json()
            files = data.get("files", {})
            result = {
                "has_readme": files.get("readme") is not None,
                "has_contributing": files.get("contributing") is not None,
            }
        except httpx.HTTPStatusError:
            result = {"has_readme": False, "has_contributing": False}

        self._cache.set(cache_key, result, ttl=REPO_TTL)
        return result

    # ── CI check ────────────────────────────────────────────────

    def _check_ci(self, full_name: str) -> bool:
        cache_key = f"ci:{full_name}"
        cached = self._cache.get(cache_key)
        if cached is not None:
            return cached

        try:
            resp = self._client.get(
                f"/repos/{full_name}/actions/workflows", params={"per_page": 1}
            )
            resp.raise_for_status()
            has_ci = resp.json().get("total_count", 0) > 0
        except httpx.HTTPStatusError:
            has_ci = False

        self._cache.set(cache_key, has_ci, ttl=REPO_TTL)
        return has_ci

    # ── Query builder ───────────────────────────────────────────

    @staticmethod
    def _build_synonym_clause(topics: list[str]) -> str | None:
        """Build an OR-clause from synonym expansions of expandable topics.

        Multi-word and hyphenated phrases are quoted for GitHub search syntax.
        The clause is capped at ``_MAX_SYNONYM_QUERY_TERMS`` terms to stay
        within GitHub's query-complexity limits; the full synonym list is
        still used for post-validation in ``_issue_has_topic_intent``.

        Returns e.g. ``'(cli OR "command line" OR argv)'`` or ``None`` if
        no topics have synonyms.
        """
        all_terms: list[str] = []
        for topic in topics:
            key = topic.lower()
            if key in TOPIC_SYNONYMS:
                all_terms.extend(TOPIC_SYNONYMS[key])
        if not all_terms:
            return None
        # Deduplicate while preserving order
        seen: set[str] = set()
        unique: list[str] = []
        for term in all_terms:
            low = term.lower()
            if low not in seen:
                seen.add(low)
                unique.append(term)
        # Truncate for GitHub query; post-validation uses the full list
        unique = unique[:_MAX_SYNONYM_QUERY_TERMS]
        # Quote phrases containing spaces or hyphens (bare `-` is NOT in GH search)
        parts = [f'"{t}"' if (" " in t or "-" in t) else t for t in unique]
        return "(" + " OR ".join(parts) + ")"

    @staticmethod
    def _build_search_query(
        query: ParsedQuery, *, synonym_clause: str | None = None
    ) -> str:
        """Build the GitHub search query string from parsed fields.

        When *synonym_clause* is provided (strict pass), it replaces the
        bare topic/keyword terms.  Otherwise the original broad behaviour
        is preserved (relaxed pass).
        """
        parts = ["is:issue", "is:open"]

        if query.exclude_archived:
            parts.append("archived:false")

        # Add language filters
        for lang in query.languages:
            parts.append(f"language:{lang}")

        # Add keyword / topic terms — OR synonym clause for strict pass
        if synonym_clause is not None:
            parts.append(synonym_clause)
            # Include keywords that are NOT already covered by the synonym clause
            expandable = {t.lower() for t in query.topics if t.lower() in TOPIC_SYNONYMS}
            extra_kw = [k for k in query.keywords if k.lower() not in expandable]
            if extra_kw:
                parts.append(" ".join(extra_kw))
        else:
            search_terms = query.keywords + query.topics
            if search_terms:
                parts.append(" ".join(search_terms))

        # Add star filters
        if query.min_stars is not None and query.max_stars is not None:
            parts.append(f"stars:{query.min_stars}..{query.max_stars}")
        elif query.min_stars is not None:
            parts.append(f"stars:>={query.min_stars}")
        elif query.max_stars is not None:
            parts.append(f"stars:<={query.max_stars}")

        # Add "good first issue" or "help wanted" labels for small effort
        if query.effort in ("trivial", "small"):
            parts.append('label:"good first issue","help wanted"')

        # Bug-specific exclusions: skip enhancement/feature/proposal labels
        bug_terms = {t.lower() for t in query.topics + query.keywords}
        if "bug" in bug_terms:
            for lbl in BUG_EXCLUSION_LABELS:
                parts.append(f'-label:"{lbl}"')

        return " ".join(parts)

    # ── Helpers ─────────────────────────────────────────────────

    @staticmethod
    def _extract_repo_name(html_url: str) -> str | None:
        """Extract 'owner/repo' from a GitHub issue URL."""
        # https://github.com/owner/repo/issues/123
        parts = html_url.split("github.com/")
        if len(parts) < 2:
            return None
        segments = parts[1].split("/")
        if len(segments) >= 2:
            return f"{segments[0]}/{segments[1]}"
        return None

    @staticmethod
    def _serialize_issues(issues: list[Issue]) -> list[dict]:
        return [
            {
                "number": i.number,
                "title": i.title,
                "body": i.body,
                "html_url": i.html_url,
                "labels": i.labels,
                "comments_count": i.comments_count,
                "created_at": i.created_at.isoformat() if i.created_at else None,
                "updated_at": i.updated_at.isoformat() if i.updated_at else None,
                "repo": GitHubClient._serialize_repo(i.repo) if i.repo else None,
            }
            for i in issues
        ]

    @staticmethod
    def _deserialize_issues(data: list[dict]) -> list[Issue]:
        return [
            Issue(
                number=d["number"],
                title=d["title"],
                body=d["body"],
                html_url=d["html_url"],
                labels=d["labels"],
                comments_count=d["comments_count"],
                created_at=_parse_dt(d.get("created_at")),
                updated_at=_parse_dt(d.get("updated_at")),
                repo=GitHubClient._deserialize_repo(d["repo"]) if d.get("repo") else None,
            )
            for d in data
        ]

    @staticmethod
    def _serialize_repo(meta: RepoMeta) -> dict:
        return {
            "full_name": meta.full_name,
            "stars": meta.stars,
            "forks": meta.forks,
            "pushed_at": meta.pushed_at.isoformat() if meta.pushed_at else None,
            "archived": meta.archived,
            "language": meta.language,
            "topics": meta.topics,
            "has_readme": meta.has_readme,
            "has_contributing": meta.has_contributing,
            "has_ci": meta.has_ci,
        }

    @staticmethod
    def _deserialize_repo(data: dict) -> RepoMeta:
        return RepoMeta(
            full_name=data["full_name"],
            stars=data["stars"],
            forks=data["forks"],
            pushed_at=_parse_dt(data.get("pushed_at")),
            archived=data["archived"],
            language=data.get("language"),
            topics=data.get("topics", []),
            has_readme=data.get("has_readme", False),
            has_contributing=data.get("has_contributing", False),
            has_ci=data.get("has_ci", False),
        )

    def close(self) -> None:
        self._client.close()
        self._cache.close()


def _parse_dt(value: str | None) -> datetime | None:
    """Parse an ISO-8601 datetime string into a timezone-aware datetime."""
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except (ValueError, AttributeError):
        return None

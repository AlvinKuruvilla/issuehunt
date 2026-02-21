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
        cache_key = f"search:{q}:{query.limit}"

        cached = self._cache.get(cache_key)
        if cached is not None:
            return self._deserialize_issues(cached)

        params = {"q": q, "sort": "updated", "order": "desc", "per_page": query.limit}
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
    def _build_search_query(query: ParsedQuery) -> str:
        """Build the GitHub search query string from parsed fields."""
        parts = ["is:issue", "is:open"]

        if query.exclude_archived:
            parts.append("archived:false")

        # Add language filters
        for lang in query.languages:
            parts.append(f"language:{lang}")

        # Add keyword / topic terms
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

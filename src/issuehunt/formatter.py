"""Output formatting for CLI and JSON modes.

Renders scored issues as either a human-friendly CLI listing or
machine-readable JSON.
"""

from __future__ import annotations

import json

from issuehunt.models import ScoredIssue

# ── Effort display labels ───────────────────────────────────────
_EFFORT_DISPLAY: dict[str, str] = {
    "trivial": "Trivial (~1-2h)",
    "small": "Small (~4-8h)",
    "medium": "Medium (~1-3d)",
    "large": "Large (~1-2w)",
    "unknown": "Unknown",
}


def format_cli(results: list[ScoredIssue], explain: bool = False) -> str:
    """Render results as a human-friendly CLI listing."""
    if not results:
        return "No matching issues found."

    lines: list[str] = []
    for rank, scored in enumerate(results, 1):
        issue = scored.issue
        repo_name = issue.repo.full_name if issue.repo else "unknown/repo"
        effort = _EFFORT_DISPLAY.get(scored.estimated_effort, scored.estimated_effort)

        badge = f"  [{scored.retrieval_pass}]"
        lines.append(
            f"[{rank}] {repo_name}#{issue.number}"
            f"{'':>{60 - len(f'[{rank}] {repo_name}#{issue.number}')}}"
            f"Score: {scored.score.display_score}{badge}"
        )
        lines.append(f"    {issue.title}")
        lines.append("")
        lines.append(f"    Effort: {effort}")

        if scored.reasons:
            lines.append("")
            lines.append("    Why:")
            for reason in scored.reasons:
                lines.append(f"    - {reason}")

        if explain:
            lines.append("")
            lines.append("    Score breakdown:")
            lines.append(f"      Relevance:      {scored.score.relevance:.2f}")
            lines.append(f"      Activity:       {scored.score.activity:.2f}")
            lines.append(f"      Feasibility:    {scored.score.feasibility:.2f}")
            lines.append(f"      Maintainable:   {scored.score.maintainability:.2f}")
            lines.append(f"      Contribution:   {scored.score.contribution:.2f}")
            lines.append(f"      Weighted base:  {scored.score.base_total:.3f}")
            if scored.score.effort_fit < 1.0:
                lines.append(f"      Effort fit:     {scored.score.effort_fit:.2f} (multiplier)")
            lines.append(f"      Final:          {scored.score.total:.3f}")

        lines.append("")
        lines.append(f"    {issue.html_url}")
        lines.append("")
        lines.append("-" * 72)

    return "\n".join(lines)


def format_json(results: list[ScoredIssue], explain: bool = False) -> str:
    """Render results as a JSON array."""
    items = []
    for scored in results:
        issue = scored.issue
        entry: dict = {
            "repo": issue.repo.full_name if issue.repo else None,
            "number": issue.number,
            "title": issue.title,
            "url": issue.html_url,
            "score": scored.score.display_score,
            "effort": scored.estimated_effort,
            "retrieval_pass": scored.retrieval_pass,
            "reasons": scored.reasons,
        }
        if explain:
            entry["breakdown"] = {
                "relevance": round(scored.score.relevance, 3),
                "activity": round(scored.score.activity, 3),
                "feasibility": round(scored.score.feasibility, 3),
                "maintainability": round(scored.score.maintainability, 3),
                "contribution": round(scored.score.contribution, 3),
                "weighted_base": round(scored.score.base_total, 3),
                "effort_fit": round(scored.score.effort_fit, 3),
                "final": round(scored.score.total, 3),
            }
        items.append(entry)

    return json.dumps(items, indent=2)

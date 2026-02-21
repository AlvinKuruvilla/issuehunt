"""Typer CLI application — the main entry point for issuehunt.

Wires together query parsing, GitHub fetching, scoring, and formatting
into a single pipeline invoked by the ``issuehunt`` command.
"""

from __future__ import annotations

import json
import sys
from typing import Annotated, Optional

import typer
from dotenv import load_dotenv

load_dotenv()

from issuehunt import __version__
from issuehunt.cache import Cache
from issuehunt.formatter import format_cli, format_json
from issuehunt.github_client import GitHubClient
from issuehunt.query_parser import merge_cli_flags, parse_query
from issuehunt.scoring import score_issues

app = typer.Typer(
    name="issuehunt",
    help="Find GitHub issues worth contributing to.",
    add_completion=False,
)


def _version_callback(value: bool) -> None:
    if value:
        typer.echo(f"issuehunt {__version__}")
        raise typer.Exit()


@app.command()
def hunt(
    query: Annotated[
        str,
        typer.Argument(help="Natural language query describing what you want to work on"),
    ],
    lang: Annotated[
        Optional[str],
        typer.Option("--lang", "-l", help="Comma-separated languages to boost"),
    ] = None,
    topics: Annotated[
        Optional[str],
        typer.Option("--topics", "-t", help="Comma-separated topics to boost"),
    ] = None,
    time: Annotated[
        Optional[str],
        typer.Option("--time", help="Time budget: 2h, 4h, day, weekend, week"),
    ] = None,
    min_stars: Annotated[
        Optional[int],
        typer.Option("--min-stars", help="Minimum repo stars"),
    ] = None,
    max_stars: Annotated[
        Optional[int],
        typer.Option("--max-stars", help="Maximum repo stars"),
    ] = None,
    exclude_archived: Annotated[
        bool,
        typer.Option("--exclude-archived", help="Exclude archived repos"),
    ] = True,
    limit: Annotated[
        int,
        typer.Option("--limit", "-n", help="Number of results"),
    ] = 10,
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Output as JSON"),
    ] = False,
    explain: Annotated[
        bool,
        typer.Option("--explain", "-e", help="Show score breakdown"),
    ] = False,
    debug_query: Annotated[
        bool,
        typer.Option("--debug-query", help="Show parsed query and exit"),
    ] = False,
    version: Annotated[
        Optional[bool],
        typer.Option("--version", "-v", callback=_version_callback, is_eager=True),
    ] = None,
) -> None:
    """Search GitHub for issues matching your query, scored and ranked."""
    # 1. Parse
    parsed = parse_query(query)
    parsed = merge_cli_flags(
        parsed,
        lang=lang,
        topics=topics,
        time=time,
        min_stars=min_stars,
        max_stars=max_stars,
        exclude_archived=exclude_archived,
        limit=limit,
    )

    # 1b. Debug: show parsed query and exit
    if debug_query:
        from dataclasses import asdict
        typer.echo(json.dumps(asdict(parsed), indent=2, default=str))
        raise typer.Exit()

    # 2. Fetch (two-pass: strict + relaxed backfill)
    cache = Cache()
    client = GitHubClient(cache=cache)
    try:
        issue_pairs = client.search_issues_two_pass(parsed)
    except Exception as exc:
        typer.secho(f"Error fetching issues: {exc}", fg=typer.colors.RED, err=True)
        sys.exit(1)
    finally:
        client.close()

    if not issue_pairs:
        typer.echo("No matching issues found.")
        raise typer.Exit()

    # Build pass map before scoring
    pass_by_url = {issue.html_url: pass_label for issue, pass_label in issue_pairs}
    issues = [issue for issue, _ in issue_pairs]

    # 3. Score
    results = score_issues(issues, parsed)

    # Tag each scored issue with its retrieval pass
    for scored in results:
        scored.retrieval_pass = pass_by_url.get(scored.issue.html_url, "relaxed")

    # 4. Format
    if json_output:
        typer.echo(format_json(results, explain=explain))
    else:
        typer.echo(format_cli(results, explain=explain))

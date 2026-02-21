# issuehunt

[![Python 3.11+](https://img.shields.io/badge/python-3.11+-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)

CLI tool that converts natural language queries into ranked GitHub issues worth contributing to.

> "Give me 10 issues I'd actually work on this weekend — with reasons."

## Installation

```bash
pip install issuehunt
```

## Setup

Set your GitHub personal access token:

```bash
export GITHUB_TOKEN=ghp_...
```

## Usage

```bash
issuehunt "small rust security bug I can fix this weekend"
```

### Flags

| Flag | Description | Example |
|------|-------------|---------|
| `--lang` | Boost language relevance | `--lang rust,python` |
| `--topics` | Boost topic relevance | `--topics security,cli` |
| `--time` | Soft time budget (penalizes larger issues) | `--time weekend` |
| `--min-stars` | Minimum repo stars | `--min-stars 50` |
| `--max-stars` | Maximum repo stars | `--max-stars 50000` |
| `--exclude-archived` | Exclude archived repos | `--exclude-archived` |
| `--limit` | Number of results | `--limit 10` |
| `--json` | JSON output | `--json` |
| `--explain` | Show score breakdown | `--explain` |

Flags are **soft scoring influences**, not hard filters. `--lang rust` boosts Rust issues in the Relevance score rather than excluding everything else. `--time weekend` penalizes issues that look too large for a weekend in the Feasibility score.

## Scoring

Each issue is scored 0-10 using five weighted sub-scores:

| Sub-Score | Weight | Signals |
|-----------|--------|---------|
| **Relevance** | 30% | Language match, topic overlap, keyword overlap |
| **Activity** | 25% | Issue freshness, repo freshness, comment velocity |
| **Feasibility** | 20% | Issue length, repro steps, stack traces, file mentions, time budget fit |
| **Maintainability** | 15% | Stars, CI presence, README, repo dormancy |
| **Contribution Likelihood** | 10% | CONTRIBUTING.md, license, maintainer responsiveness |

## Example Output

```
[1] tokio-rs/tokio#5432                                          Score: 8.7
    Fix panic in parser when input is malformed

    Effort: Small (~4-8h)

    Why:
    - Rust + parsing keyword match
    - Active repo (last commit 2 days ago)
    - Maintainer responded within 24h
    - Includes reproduction steps

    https://github.com/tokio-rs/tokio/issues/5432
```

## License

MIT

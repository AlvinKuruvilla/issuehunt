"""Tests for the rule-based query parser and CLI flag merging."""

from __future__ import annotations

from issuehunt.query_parser import merge_cli_flags, parse_query


# ── Basic parsing ───────────────────────────────────────────────

class TestParseQuery:
    def test_empty_query(self):
        q = parse_query("")
        assert q.raw_query == ""
        assert q.languages == []
        assert q.topics == []
        assert q.effort is None

    def test_language_detection_rust(self):
        q = parse_query("rust bug")
        assert "rust" in q.languages

    def test_language_detection_python_alias(self):
        q = parse_query("py script issue")
        assert "python" in q.languages

    def test_language_detection_js_alias(self):
        q = parse_query("js frontend bug")
        assert "javascript" in q.languages

    def test_language_detection_golang_alias(self):
        q = parse_query("golang networking issue")
        assert "go" in q.languages

    def test_language_detection_cpp_alias(self):
        q = parse_query("c++ memory leak")
        assert "cpp" in q.languages

    def test_multiple_languages(self):
        q = parse_query("python or rust project")
        assert "python" in q.languages
        assert "rust" in q.languages

    def test_effort_small(self):
        q = parse_query("small easy bug")
        assert q.effort == "small"

    def test_effort_large(self):
        q = parse_query("complex refactoring task")
        assert q.effort == "large"

    def test_effort_trivial(self):
        q = parse_query("quick fix")
        assert q.effort == "trivial"

    def test_time_budget_weekend(self):
        q = parse_query("something I can do this weekend")
        assert q.time_budget_hours == 16.0

    def test_time_budget_2h(self):
        q = parse_query("2h task")
        assert q.time_budget_hours == 2.0

    def test_topic_detection(self):
        q = parse_query("security vulnerability in api")
        assert "security" in q.topics
        assert "api" in q.topics

    def test_keyword_extraction(self):
        q = parse_query("memory leak bug")
        assert "memory" in q.keywords
        assert "leak" in q.keywords

    def test_stop_words_removed(self):
        q = parse_query("I can fix this for the")
        # All stop words — nothing left as keywords
        assert q.keywords == []

    def test_full_query(self):
        q = parse_query("small rust security bug I can fix this weekend")
        assert "rust" in q.languages
        assert "security" in q.topics
        assert q.effort == "small"
        # "weekend" explicit time keyword overrides effort-inferred budget
        assert q.time_budget_hours == 16.0
        assert "bug" in q.keywords

    def test_no_duplicate_languages(self):
        q = parse_query("rust rust rust")
        assert q.languages.count("rust") == 1

    # ── Effort → time budget inference ──────────────────────────

    def test_effort_infers_time_budget(self):
        """'small' without explicit time keyword should set time_budget_hours."""
        q = parse_query("small rust bug")
        assert q.effort == "small"
        assert q.time_budget_hours == 8.0
        assert q.time_budget_source == "effort"

    def test_trivial_infers_time_budget(self):
        q = parse_query("quick rust bug")
        assert q.effort == "trivial"
        assert q.time_budget_hours == 2.0
        assert q.time_budget_source == "effort"

    def test_explicit_time_overrides_effort_inference(self):
        """'small' implies 8h but 'weekend' should win with explicit source."""
        q = parse_query("small rust weekend project")
        assert q.time_budget_hours == 16.0
        assert q.time_budget_source == "explicit"

    def test_no_effort_no_inferred_budget(self):
        """No effort keyword → time_budget_hours stays None."""
        q = parse_query("rust bug")
        assert q.effort is None
        assert q.time_budget_hours is None
        assert q.time_budget_source is None

    def test_large_effort_no_inferred_budget(self):
        """'large' should NOT infer a time budget — user is open to big tasks."""
        q = parse_query("large rust project")
        assert q.effort == "large"
        assert q.time_budget_hours is None
        assert q.time_budget_source is None


# ── CLI flag merging ────────────────────────────────────────────

class TestMergeCliFlags:
    def test_lang_flag_overrides(self):
        q = parse_query("python bug")
        merged = merge_cli_flags(q, lang="rust,go")
        assert merged.languages == ["rust", "go"]
        assert "python" not in merged.languages

    def test_topics_flag_overrides(self):
        q = parse_query("security api")
        merged = merge_cli_flags(q, topics="cli,parser")
        assert merged.topics == ["cli", "parser"]

    def test_time_flag_overrides(self):
        q = parse_query("weekend project")
        merged = merge_cli_flags(q, time="2h")
        assert merged.time_budget_hours == 2.0
        assert merged.time_budget_source == "explicit"

    def test_time_flag_overrides_effort_source(self):
        """--time flag should set source to explicit even if effort inferred it."""
        q = parse_query("small rust bug")
        assert q.time_budget_source == "effort"
        merged = merge_cli_flags(q, time="weekend")
        assert merged.time_budget_hours == 16.0
        assert merged.time_budget_source == "explicit"

    def test_star_filters(self):
        q = parse_query("any bug")
        merged = merge_cli_flags(q, min_stars=100, max_stars=5000)
        assert merged.min_stars == 100
        assert merged.max_stars == 5000

    def test_limit(self):
        q = parse_query("bug")
        merged = merge_cli_flags(q, limit=25)
        assert merged.limit == 25

    def test_lang_alias_resolution(self):
        q = parse_query("bug")
        merged = merge_cli_flags(q, lang="py,js")
        assert "python" in merged.languages
        assert "javascript" in merged.languages

    def test_exclude_archived_default(self):
        q = parse_query("bug")
        merged = merge_cli_flags(q)
        assert merged.exclude_archived is True

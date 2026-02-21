"""SQLite-backed cache with TTL support.

Stores GitHub API responses at ~/.cache/issuehunt/cache.db to respect
rate limits and speed up repeated queries.
"""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path

# Default TTLs in seconds
SEARCH_TTL = 15 * 60   # 15 minutes — issue search data changes frequently
REPO_TTL = 60 * 60     # 60 minutes — repo metadata is relatively stable

DEFAULT_DB_PATH = Path.home() / ".cache" / "issuehunt" / "cache.db"


class Cache:
    """Simple key-value cache backed by SQLite with per-entry TTL."""

    def __init__(self, db_path: Path | None = None) -> None:
        self._db_path = db_path or DEFAULT_DB_PATH
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self._db_path))
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS cache (
                key   TEXT PRIMARY KEY,
                value TEXT NOT NULL,
                ttl   INTEGER NOT NULL,
                ts    REAL NOT NULL
            )
            """
        )
        self._conn.commit()

    def get(self, key: str) -> object | None:
        """Return cached value if present and not expired, else None."""
        row = self._conn.execute(
            "SELECT value, ttl, ts FROM cache WHERE key = ?", (key,)
        ).fetchone()
        if row is None:
            return None
        value, ttl, ts = row
        if time.time() - ts > ttl:
            self._conn.execute("DELETE FROM cache WHERE key = ?", (key,))
            self._conn.commit()
            return None
        return json.loads(value)

    def set(self, key: str, value: object, ttl: int = SEARCH_TTL) -> None:
        """Store a value with the given TTL (seconds)."""
        self._conn.execute(
            """
            INSERT OR REPLACE INTO cache (key, value, ttl, ts)
            VALUES (?, ?, ?, ?)
            """,
            (key, json.dumps(value, default=str), ttl, time.time()),
        )
        self._conn.commit()

    def clear(self) -> None:
        """Remove all entries."""
        self._conn.execute("DELETE FROM cache")
        self._conn.commit()

    def close(self) -> None:
        """Close the database connection."""
        self._conn.close()

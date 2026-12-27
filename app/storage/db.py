"""SQLite cache for followed shows, episodes, UK/US podcast charts, and sync state."""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator, Sequence

from app.models import ChartEntry, Episode, Show, SyncState

SCHEMA_SQL = """
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS shows (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    publisher TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '',
    image_url TEXT NOT NULL DEFAULT '',
    external_url TEXT NOT NULL DEFAULT '',
    total_episodes INTEGER NOT NULL DEFAULT 0,
    added_at TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS episodes (
    id TEXT PRIMARY KEY,
    show_id TEXT NOT NULL,
    name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    release_date TEXT NOT NULL DEFAULT '',
    release_date_precision TEXT NOT NULL DEFAULT 'day',
    duration_ms INTEGER NOT NULL DEFAULT 0,
    image_url TEXT NOT NULL DEFAULT '',
    external_url TEXT NOT NULL DEFAULT '',
    fully_played INTEGER NOT NULL DEFAULT 0,
    resume_position_ms INTEGER NOT NULL DEFAULT 0,
    has_resume_point INTEGER NOT NULL DEFAULT 1,
    saved_to_episodes INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (show_id) REFERENCES shows(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_episodes_release_date
    ON episodes (release_date DESC);

CREATE INDEX IF NOT EXISTS idx_episodes_show_id
    ON episodes (show_id);

CREATE INDEX IF NOT EXISTS idx_episodes_fully_played
    ON episodes (fully_played);

CREATE TABLE IF NOT EXISTS saved_episodes (
    id TEXT PRIMARY KEY,
    show_id TEXT NOT NULL DEFAULT '',
    show_name TEXT NOT NULL DEFAULT '',
    show_publisher TEXT NOT NULL DEFAULT '',
    show_image_url TEXT NOT NULL DEFAULT '',
    name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    release_date TEXT NOT NULL DEFAULT '',
    release_date_precision TEXT NOT NULL DEFAULT 'day',
    duration_ms INTEGER NOT NULL DEFAULT 0,
    image_url TEXT NOT NULL DEFAULT '',
    external_url TEXT NOT NULL DEFAULT '',
    fully_played INTEGER NOT NULL DEFAULT 0,
    resume_position_ms INTEGER NOT NULL DEFAULT 0,
    has_resume_point INTEGER NOT NULL DEFAULT 1,
    added_at TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_saved_episodes_added_at
    ON saved_episodes (added_at DESC);

CREATE TABLE IF NOT EXISTS chart_entries (
    region TEXT NOT NULL,
    rank INTEGER NOT NULL,
    show_id TEXT NOT NULL DEFAULT '',
    show_uri TEXT NOT NULL DEFAULT '',
    show_name TEXT NOT NULL,
    publisher TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '',
    image_url TEXT NOT NULL DEFAULT '',
    external_url TEXT NOT NULL DEFAULT '',
    rank_move TEXT NOT NULL DEFAULT 'UNCHANGED',
    fetched_at TEXT NOT NULL,
    PRIMARY KEY (region, rank)
);

CREATE TABLE IF NOT EXISTS sync_meta (
    key TEXT PRIMARY KEY,
    value TEXT
);
"""


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _escape_like(term: str) -> str:
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


class PodcastStore:
    """Thread-safe SQLite store (one connection per operation, WAL mode)."""

    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path)

    def init_db(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.executescript(SCHEMA_SQL)
            cols = {
                row["name"]
                for row in conn.execute("PRAGMA table_info(episodes)").fetchall()
            }
            if "saved_to_episodes" not in cols:
                conn.execute(
                    "ALTER TABLE episodes ADD COLUMN saved_to_episodes INTEGER NOT NULL DEFAULT 0"
                )
            if "has_resume_point" not in cols:
                conn.execute(
                    "ALTER TABLE episodes ADD COLUMN has_resume_point INTEGER NOT NULL DEFAULT 1"
                )

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path, timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def replace_library(self, shows: Sequence[Show], episodes: Sequence[Episode]) -> None:
        """Atomically update followed shows and their recent episodes."""
        now = _utc_now_iso()
        show_ids = [s.id for s in shows]

        with self._connect() as conn:
            # Remove shows the user no longer follows (episodes cascade-delete)
            if show_ids:
                placeholders = ",".join("?" for _ in show_ids)
                conn.execute(f"DELETE FROM shows WHERE id NOT IN ({placeholders})", show_ids)
            else:
                conn.execute("DELETE FROM shows")

            conn.executemany(
                """
                INSERT INTO shows (
                    id, name, publisher, description, image_url, external_url,
                    total_episodes, added_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    name = excluded.name,
                    publisher = excluded.publisher,
                    description = excluded.description,
                    image_url = excluded.image_url,
                    external_url = excluded.external_url,
                    total_episodes = excluded.total_episodes,
                    added_at = excluded.added_at,
                    updated_at = excluded.updated_at
                """,
                [
                    (
                        s.id,
                        s.name,
                        s.publisher,
                        s.description,
                        s.image_url,
                        s.external_url,
                        s.total_episodes,
                        s.added_at,
                        now,
                    )
                    for s in shows
                ],
            )

            # Replace episodes for the synced shows with fresh Spotify state
            conn.execute("DELETE FROM episodes")
            conn.executemany(
                """
                INSERT INTO episodes (
                    id, show_id, name, description, release_date, release_date_precision,
                    duration_ms, image_url, external_url, fully_played, resume_position_ms,
                    has_resume_point, saved_to_episodes, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    show_id = excluded.show_id,
                    name = excluded.name,
                    description = excluded.description,
                    release_date = excluded.release_date,
                    release_date_precision = excluded.release_date_precision,
                    duration_ms = excluded.duration_ms,
                    image_url = excluded.image_url,
                    external_url = excluded.external_url,
                    fully_played = excluded.fully_played,
                    resume_position_ms = excluded.resume_position_ms,
                    has_resume_point = excluded.has_resume_point,
                    saved_to_episodes = excluded.saved_to_episodes,
                    updated_at = excluded.updated_at
                """,
                [
                    (
                        e.id,
                        e.show_id,
                        e.name,
                        e.description,
                        e.release_date,
                        e.release_date_precision,
                        e.duration_ms,
                        e.image_url,
                        e.external_url,
                        1 if e.fully_played else 0,
                        e.resume_position_ms,
                        1 if e.has_resume_point else 0,
                        1 if e.saved_to_episodes else 0,
                        now,
                    )
                    for e in episodes
                ],
            )

            self._set_meta_in_tx(conn, "show_count", str(len(shows)))
            self._set_meta_in_tx(conn, "episode_count", str(len(episodes)))

    def replace_chart_entries(self, region: str, entries: Sequence[ChartEntry]) -> None:
        """Replace cached chart entries for a region ('gb' or 'us')."""
        region_key = region.lower()
        now = _utc_now_iso()
        with self._connect() as conn:
            conn.execute("DELETE FROM chart_entries WHERE region = ?", (region_key,))
            conn.executemany(
                """
                INSERT INTO chart_entries (
                    region, rank, show_id, show_uri, show_name, publisher,
                    description, image_url, external_url, rank_move, fetched_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        region_key,
                        entry.rank,
                        entry.show_id,
                        entry.show_uri,
                        entry.show_name,
                        entry.publisher,
                        entry.description,
                        entry.image_url,
                        entry.external_url,
                        entry.rank_move,
                        entry.fetched_at or now,
                    )
                    for entry in entries
                ],
            )

    def list_shows(self) -> list[Show]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT
                    s.id,
                    s.name,
                    s.publisher,
                    s.description,
                    s.image_url,
                    s.external_url,
                    s.total_episodes,
                    s.added_at,
                    COUNT(e.id) AS episode_count,
                    SUM(CASE WHEN e.fully_played = 0 THEN 1 ELSE 0 END) AS unplayed_count
                FROM shows s
                LEFT JOIN episodes e ON e.show_id = s.id
                GROUP BY s.id
                ORDER BY LOWER(s.name) ASC
                """
            ).fetchall()

        return [
            Show(
                id=row["id"],
                name=row["name"],
                publisher=row["publisher"],
                description=row["description"],
                image_url=row["image_url"],
                external_url=row["external_url"],
                total_episodes=row["total_episodes"],
                added_at=row["added_at"],
                episode_count=row["episode_count"] or 0,
                unplayed_count=row["unplayed_count"] or 0,
            )
            for row in rows
        ]

    def query_episodes(
        self,
        *,
        show_id: str | None = None,
        unplayed_only: bool = False,
        search: str | None = None,
        limit: int = 250,
    ) -> list[Episode]:
        clauses: list[str] = []
        params: list[object] = []

        if show_id:
            clauses.append("e.show_id = ?")
            params.append(show_id)

        if unplayed_only:
            clauses.append("e.fully_played = 0")

        if search and search.strip():
            escaped = f"%{_escape_like(search.strip().lower())}%"
            clauses.append(
                "(LOWER(e.name) LIKE ? ESCAPE '\\' "
                "OR LOWER(e.description) LIKE ? ESCAPE '\\' "
                "OR LOWER(s.name) LIKE ? ESCAPE '\\')"
            )
            params.extend([escaped, escaped, escaped])

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(limit)

        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT
                    e.id,
                    e.show_id,
                    e.name,
                    e.description,
                    e.release_date,
                    e.release_date_precision,
                    e.duration_ms,
                    e.image_url,
                    e.external_url,
                    e.fully_played,
                    e.resume_position_ms,
                    e.has_resume_point,
                    e.saved_to_episodes,
                    s.name AS show_name,
                    s.publisher AS show_publisher,
                    s.image_url AS show_image_url
                FROM episodes e
                INNER JOIN shows s ON s.id = e.show_id
                {where_sql}
                ORDER BY e.release_date DESC, e.id DESC
                LIMIT ?
                """,
                params,
            ).fetchall()

        return [
            Episode(
                id=row["id"],
                show_id=row["show_id"],
                name=row["name"],
                description=row["description"],
                release_date=row["release_date"],
                release_date_precision=row["release_date_precision"],
                duration_ms=row["duration_ms"],
                image_url=row["image_url"] or row["show_image_url"],
                external_url=row["external_url"],
                fully_played=bool(row["fully_played"]),
                resume_position_ms=row["resume_position_ms"],
                has_resume_point=bool(row["has_resume_point"]),
                saved_to_episodes=bool(row["saved_to_episodes"]),
                show_name=row["show_name"],
                show_publisher=row["show_publisher"],
                show_image_url=row["show_image_url"],
            )
            for row in rows
        ]

    def replace_saved_episodes(self, episodes: Sequence[Episode]) -> None:
        """Atomically replace the cached 'Your Episodes' playlist and reconcile feed saved flags."""
        now = _utc_now_iso()
        saved_ids = [e.id for e in episodes]

        with self._connect() as conn:
            conn.execute("DELETE FROM saved_episodes")
            conn.executemany(
                """
                INSERT INTO saved_episodes (
                    id, show_id, show_name, show_publisher, show_image_url,
                    name, description, release_date, release_date_precision,
                    duration_ms, image_url, external_url, fully_played,
                    resume_position_ms, has_resume_point, added_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    show_id = excluded.show_id,
                    show_name = excluded.show_name,
                    show_publisher = excluded.show_publisher,
                    show_image_url = excluded.show_image_url,
                    name = excluded.name,
                    description = excluded.description,
                    release_date = excluded.release_date,
                    release_date_precision = excluded.release_date_precision,
                    duration_ms = excluded.duration_ms,
                    image_url = excluded.image_url,
                    external_url = excluded.external_url,
                    fully_played = excluded.fully_played,
                    resume_position_ms = excluded.resume_position_ms,
                    has_resume_point = excluded.has_resume_point,
                    added_at = excluded.added_at,
                    updated_at = excluded.updated_at
                """,
                [
                    (
                        e.id,
                        e.show_id,
                        e.show_name,
                        e.show_publisher,
                        e.show_image_url,
                        e.name,
                        e.description,
                        e.release_date,
                        e.release_date_precision,
                        e.duration_ms,
                        e.image_url,
                        e.external_url,
                        1 if e.fully_played else 0,
                        e.resume_position_ms,
                        1 if e.has_resume_point else 0,
                        e.added_at,
                        now,
                    )
                    for e in episodes
                ],
            )

            # Reconcile saved_to_episodes flag in the main feed table
            if saved_ids:
                placeholders = ",".join("?" for _ in saved_ids)
                conn.execute(
                    f"UPDATE episodes SET saved_to_episodes = 1 WHERE id IN ({placeholders})",
                    saved_ids,
                )
            self._set_meta_in_tx(conn, "saved_episode_count", str(len(episodes)))

    def list_saved_episodes(self, limit: int = 500) -> list[Episode]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT
                    id, show_id, show_name, show_publisher, show_image_url,
                    name, description, release_date, release_date_precision,
                    duration_ms, image_url, external_url, fully_played,
                    resume_position_ms, has_resume_point, added_at
                FROM saved_episodes
                ORDER BY added_at DESC, release_date DESC, id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()

        return [
            Episode(
                id=row["id"],
                show_id=row["show_id"],
                name=row["name"],
                description=row["description"],
                release_date=row["release_date"],
                release_date_precision=row["release_date_precision"],
                duration_ms=row["duration_ms"],
                image_url=row["image_url"] or row["show_image_url"],
                external_url=row["external_url"],
                fully_played=bool(row["fully_played"]),
                resume_position_ms=row["resume_position_ms"],
                has_resume_point=bool(row["has_resume_point"]),
                saved_to_episodes=True,
                added_at=row["added_at"],
                show_name=row["show_name"],
                show_publisher=row["show_publisher"],
                show_image_url=row["show_image_url"],
            )
            for row in rows
        ]

    def mark_episode_saved(self, episode_id: str) -> None:
        now = _utc_now_iso()
        with self._connect() as conn:
            conn.execute(
                "UPDATE episodes SET saved_to_episodes = 1 WHERE id = ?",
                (episode_id,),
            )
            row = conn.execute(
                """
                SELECT
                    e.id, e.show_id, s.name AS show_name, s.publisher AS show_publisher,
                    s.image_url AS show_image_url, e.name, e.description,
                    e.release_date, e.release_date_precision, e.duration_ms,
                    e.image_url, e.external_url, e.fully_played,
                    e.resume_position_ms, e.has_resume_point
                FROM episodes e
                INNER JOIN shows s ON s.id = e.show_id
                WHERE e.id = ?
                """,
                (episode_id,),
            ).fetchone()
            if row is not None:
                conn.execute(
                    """
                    INSERT INTO saved_episodes (
                        id, show_id, show_name, show_publisher, show_image_url,
                        name, description, release_date, release_date_precision,
                        duration_ms, image_url, external_url, fully_played,
                        resume_position_ms, has_resume_point, added_at, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(id) DO UPDATE SET
                        added_at = excluded.added_at,
                        updated_at = excluded.updated_at
                    """,
                    (
                        row["id"],
                        row["show_id"],
                        row["show_name"],
                        row["show_publisher"],
                        row["show_image_url"],
                        row["name"],
                        row["description"],
                        row["release_date"],
                        row["release_date_precision"],
                        row["duration_ms"],
                        row["image_url"] or row["show_image_url"],
                        row["external_url"],
                        row["fully_played"],
                        row["resume_position_ms"],
                        row["has_resume_point"],
                        now,
                        now,
                    ),
                )

    def remove_saved_episode(self, episode_id: str) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM saved_episodes WHERE id = ?", (episode_id,))
            conn.execute(
                "UPDATE episodes SET saved_to_episodes = 0 WHERE id = ?",
                (episode_id,),
            )

    def get_charts(self, region: str) -> list[ChartEntry]:
        region_key = region.lower()
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT
                    c.region,
                    c.rank,
                    c.show_id,
                    c.show_uri,
                    c.show_name,
                    c.publisher,
                    c.description,
                    c.image_url,
                    c.external_url,
                    c.rank_move,
                    c.fetched_at,
                    CASE WHEN s.id IS NOT NULL THEN 1 ELSE 0 END AS is_followed
                FROM chart_entries c
                LEFT JOIN shows s
                    ON (c.show_id != '' AND s.id = c.show_id)
                    OR LOWER(s.name) = LOWER(c.show_name)
                WHERE c.region = ?
                ORDER BY c.rank ASC
                """,
                (region_key,),
            ).fetchall()

        return [
            ChartEntry(
                region=row["region"],
                rank=row["rank"],
                show_id=row["show_id"],
                show_uri=row["show_uri"],
                show_name=row["show_name"],
                publisher=row["publisher"],
                description=row["description"],
                image_url=row["image_url"],
                external_url=row["external_url"],
                rank_move=row["rank_move"],
                fetched_at=row["fetched_at"],
                is_followed=bool(row["is_followed"]),
            )
            for row in rows
        ]

    def set_sync_meta(self, updates: dict[str, str | None]) -> None:
        with self._connect() as conn:
            for key, value in updates.items():
                self._set_meta_in_tx(conn, key, value)

    @staticmethod
    def _set_meta_in_tx(conn: sqlite3.Connection, key: str, value: str | None) -> None:
        if value is None:
            conn.execute("DELETE FROM sync_meta WHERE key = ?", (key,))
        else:
            conn.execute(
                """
                INSERT INTO sync_meta (key, value) VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
                """,
                (key, value),
            )

    def get_sync_state(self) -> SyncState:
        with self._connect() as conn:
            rows = conn.execute("SELECT key, value FROM sync_meta").fetchall()
            counts = conn.execute(
                """
                SELECT
                    (SELECT COUNT(*) FROM shows) AS shows_n,
                    (SELECT COUNT(*) FROM episodes) AS episodes_n,
                    (SELECT COUNT(*) FROM saved_episodes) AS saved_n
                """
            ).fetchone()

        meta = {row["key"]: row["value"] for row in rows}
        return SyncState(
            last_synced_at=meta.get("last_synced_at"),
            last_sync_status=meta.get("last_sync_status", "never"),
            last_sync_error=meta.get("last_sync_error"),
            charts_synced_at=meta.get("charts_synced_at"),
            charts_status=meta.get("charts_status", "never"),
            charts_error=meta.get("charts_error"),
            show_count=counts["shows_n"] if counts else 0,
            episode_count=counts["episodes_n"] if counts else 0,
            saved_episode_count=counts["saved_n"] if counts else 0,
        )

"""Orchestrates Spotify library sync, Top 20 UK/US charts sync, and background scheduling."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Protocol

from app.auth.base import AuthError, TokenExpiredError
from app.charts.client import ChartsFetchError
from app.models import ChartEntry, Episode, Show
from app.spotify.client import SpotifyAPIError
from app.storage.db import PodcastStore

logger = logging.getLogger(__name__)


class LibraryFetcher(Protocol):
    async def fetch_library(self) -> tuple[list[Show], list[Episode]]: ...
    async def fetch_saved_episodes(self) -> list[Episode]: ...


class ChartsFetcher(Protocol):
    async def fetch_uk_and_us(self) -> dict[str, list[ChartEntry]]: ...


@dataclass(slots=True)
class SyncResult:
    ok: bool
    token_expired: bool = False
    shows_synced: int = 0
    episodes_synced: int = 0
    saved_episodes_synced: int = 0
    charts_ok: bool = False
    error_message: str | None = None
    charts_error: str | None = None


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class SyncService:
    """Thread/task-safe coordinator for syncing Spotify shows, episodes, and charts into SQLite."""

    def __init__(
        self,
        *,
        store: PodcastStore,
        spotify_client: LibraryFetcher,
        charts_client: ChartsFetcher,
    ) -> None:
        self.store = store
        self.spotify_client = spotify_client
        self.charts_client = charts_client
        self._lock = asyncio.Lock()

    @property
    def is_syncing(self) -> bool:
        return self._lock.locked()

    async def sync_all(self, *, include_charts: bool = True) -> SyncResult:
        """Sync followed shows + latest episodes, and independently refresh UK/US Top 20 charts."""
        async with self._lock:
            result = await self._sync_library_locked()
            if include_charts:
                charts_ok, charts_err = await self._sync_charts_locked()
                result.charts_ok = charts_ok
                result.charts_error = charts_err
            return result

    async def sync_charts_only(self) -> tuple[bool, str | None]:
        async with self._lock:
            return await self._sync_charts_locked()

    async def _sync_library_locked(self) -> SyncResult:
        try:
            shows, episodes = await self.spotify_client.fetch_library()
        except TokenExpiredError as exc:
            logger.warning("Sync halted due to expired/missing Spotify token: %s", exc)
            self.store.set_sync_meta(
                {
                    "last_sync_status": "token_expired",
                    "last_sync_error": str(exc),
                }
            )
            return SyncResult(ok=False, token_expired=True, error_message=str(exc))
        except (SpotifyAPIError, AuthError) as exc:
            logger.error("Spotify library sync failed: %s", exc)
            self.store.set_sync_meta(
                {
                    "last_sync_status": "error",
                    "last_sync_error": str(exc),
                }
            )
            return SyncResult(ok=False, error_message=str(exc))
        except Exception as exc:
            logger.exception("Unexpected error during Spotify library sync")
            self.store.set_sync_meta(
                {
                    "last_sync_status": "error",
                    "last_sync_error": f"Unexpected sync error: {exc}",
                }
            )
            return SyncResult(ok=False, error_message=f"Unexpected sync error: {exc}")

        self.store.replace_library(shows, episodes)

        saved_episodes: list[Episode] = []
        fetch_saved = getattr(self.spotify_client, "fetch_saved_episodes", None)
        if callable(fetch_saved):
            try:
                saved_episodes = await fetch_saved()
                self.store.replace_saved_episodes(saved_episodes)
            except TokenExpiredError as exc:
                self.store.set_sync_meta(
                    {
                        "last_sync_status": "token_expired",
                        "last_sync_error": str(exc),
                    }
                )
                return SyncResult(ok=False, token_expired=True, error_message=str(exc))
            except Exception as exc:
                logger.warning("Could not sync 'Your Episodes' playlist: %s", exc)

        self.store.set_sync_meta(
            {
                "last_synced_at": _utc_now_iso(),
                "last_sync_status": "ok",
                "last_sync_error": None,
            }
        )
        logger.info(
            "Synced %d shows, %d episodes, and %d Your Episodes items.",
            len(shows),
            len(episodes),
            len(saved_episodes),
        )
        return SyncResult(
            ok=True,
            shows_synced=len(shows),
            episodes_synced=len(episodes),
            saved_episodes_synced=len(saved_episodes),
        )

    async def _sync_charts_locked(self) -> tuple[bool, str | None]:
        try:
            fetch_all = getattr(self.charts_client, "fetch_all_charts", None)
            if callable(fetch_all):
                charts_by_region = await fetch_all()
            else:
                charts_by_region = await self.charts_client.fetch_uk_and_us()
        except ChartsFetchError as exc:
            logger.warning("Top 20 podcast charts fetch failed: %s", exc)
            self.store.set_sync_meta(
                {
                    "charts_status": "error",
                    "charts_error": str(exc),
                }
            )
            return False, str(exc)
        except Exception as exc:
            logger.exception("Unexpected error fetching podcast charts")
            self.store.set_sync_meta(
                {
                    "charts_status": "error",
                    "charts_error": f"Unexpected charts error: {exc}",
                }
            )
            return False, f"Unexpected charts error: {exc}"

        for region, entries in charts_by_region.items():
            self.store.replace_chart_entries(region, entries)

        self.store.set_sync_meta(
            {
                "charts_synced_at": _utc_now_iso(),
                "charts_status": "ok",
                "charts_error": None,
            }
        )
        return True, None

    async def run_periodic_sync(self, interval_minutes: int) -> None:
        """Background loop refreshing podcasts & charts every `interval_minutes`."""
        if interval_minutes <= 0:
            return

        interval_seconds = interval_minutes * 60
        logger.info("Background sync scheduled every %d minutes.", interval_minutes)

        try:
            while True:
                await asyncio.sleep(interval_seconds)
                logger.info("Starting scheduled background sync.")
                await self.sync_all(include_charts=True)
        except asyncio.CancelledError:
            logger.info("Background sync task stopped.")
            raise

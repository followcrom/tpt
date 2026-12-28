"""Async Spotify Web API client (api.spotify.com only).

Handles pagination for /v1/me/shows, bounded concurrency for per-show
/v1/shows/{id}/episodes calls, 429 Retry-After backoff, and 401 delegation
to the configured AuthProvider.
"""

from __future__ import annotations

import asyncio
import logging
import random
from collections.abc import Awaitable, Callable, Sequence
from typing import Any

import httpx

from app.auth.base import AuthProvider, TokenExpiredError
from app.models import Episode, Show

logger = logging.getLogger(__name__)

SPOTIFY_API_BASE_URL = "https://api.spotify.com"


class SpotifyAPIError(Exception):
    """Raised when api.spotify.com returns a non-retryable error."""

    def __init__(self, message: str, status_code: int | None = None, detail: str = "") -> None:
        super().__init__(message)
        self.status_code = status_code
        self.detail = detail  # Spotify's own error message, when it sent one


def _playback_forbidden_error(exc: SpotifyAPIError, episode_id: str) -> SpotifyAPIError:
    """Translate a 403 from the play endpoint into a message that names the real cause."""
    reason = exc.detail.strip()
    logger.warning("Spotify refused playback of episode %s (403): %s", episode_id, reason or "no reason given")

    lowered = reason.lower()
    if "premium" in lowered:
        message = "Spotify Premium is required to start remote playback."
    elif "scope" in lowered or "permission" in lowered:
        message = (
            "Missing 'user-modify-playback-state' scope. "
            "Reconnect Spotify or mint a token with playback control."
        )
    else:
        message = "Spotify refused to play this episode. It may be for subscribers only."
        if reason:
            message += f" (Spotify said: {reason})"
    return SpotifyAPIError(message, status_code=403, detail=reason)


def _pick_image_url(images: list[dict[str, Any]] | None) -> str:
    if not images:
        return ""
    # Spotify returns images largest-first; pick medium (~300px) if available, else first
    for img in images:
        width = img.get("width") or 0
        if 200 <= width <= 400 and img.get("url"):
            return str(img["url"])
    return str(images[0].get("url") or "")


def _parse_retry_after(header_value: str | None, attempt: int) -> float:
    if header_value:
        try:
            seconds = float(header_value.strip())
            if seconds >= 0:
                return seconds + random.uniform(0.1, 0.5)
        except ValueError:
            pass
    return min(30.0, (2.0**attempt) + random.uniform(0.1, 0.5))


class SpotifyClient:
    """Client for https://api.spotify.com/v1 endpoints."""

    def __init__(
        self,
        auth: AuthProvider,
        *,
        episodes_per_show: int = 5,
        max_concurrency: int = 4,
        market: str = "",
        max_retries: int = 4,
        http_client: httpx.AsyncClient | None = None,
        sleep_fn: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.auth = auth
        self.episodes_per_show = episodes_per_show
        self.max_concurrency = max(1, max_concurrency)
        self.market = market.strip().upper()
        self.max_retries = max_retries
        self._external_client = http_client
        self._sleep = sleep_fn

    async def _request_json(
        self,
        client: httpx.AsyncClient,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        refreshed_after_401 = False

        for attempt in range(self.max_retries + 1):
            token = await self.auth.get_access_token()
            try:
                response = await client.request(
                    method,
                    path,
                    params=params,
                    json=json_body,
                    headers={
                        "Authorization": f"Bearer {token}",
                        "Accept": "application/json",
                    },
                )
            except httpx.HTTPError as exc:
                if attempt < self.max_retries:
                    await self._sleep(min(8.0, 1.0 * (2**attempt)))
                    continue
                raise SpotifyAPIError(f"Network error contacting api.spotify.com: {exc}") from exc

            if response.status_code == 401:
                if not refreshed_after_401:
                    refreshed_after_401 = True
                    new_token = await self.auth.on_unauthorized()
                    if new_token:
                        continue
                raise TokenExpiredError("Spotify API rejected the access token (401 Unauthorized).")

            if response.status_code == 429:
                if attempt >= self.max_retries:
                    raise SpotifyAPIError(
                        "Spotify API rate limit exceeded (429) after retries.",
                        status_code=429,
                    )
                delay = _parse_retry_after(response.headers.get("Retry-After"), attempt)
                logger.warning("Spotify 429 rate limit on %s; retrying in %.2fs", path, delay)
                await self._sleep(delay)
                continue

            if response.status_code >= 500:
                if attempt < self.max_retries:
                    delay = min(10.0, (1.5**attempt) + 0.5)
                    logger.warning(
                        "Spotify %s on %s; retrying in %.2fs", response.status_code, path, delay
                    )
                    await self._sleep(delay)
                    continue
                raise SpotifyAPIError(
                    f"Spotify API server error ({response.status_code}) on {path}.",
                    status_code=response.status_code,
                )

            if response.status_code >= 400:
                detail = response.text[:300]
                try:
                    err = response.json().get("error", {})
                    if isinstance(err, dict) and err.get("message"):
                        detail = str(err["message"])
                except ValueError:
                    pass
                raise SpotifyAPIError(
                    f"Spotify API error ({response.status_code}) on {path}: {detail}",
                    status_code=response.status_code,
                    detail=detail,
                )

            if not response.content or not response.content.strip():
                return {}
            return response.json()

        raise SpotifyAPIError(f"Failed request to {path} after retries.")

    async def fetch_followed_shows(self) -> list[Show]:
        """Paginate GET /v1/me/shows until all followed shows are fetched."""
        shows: list[Show] = []
        limit = 50
        offset = 0

        if self._external_client is not None:
            return await self._fetch_followed_shows_with_client(self._external_client, limit, offset)

        async with httpx.AsyncClient(base_url=SPOTIFY_API_BASE_URL, timeout=20.0) as client:
            return await self._fetch_followed_shows_with_client(client, limit, offset)

    async def _fetch_followed_shows_with_client(
        self, client: httpx.AsyncClient, limit: int, offset: int
    ) -> list[Show]:
        shows: list[Show] = []
        seen_ids: set[str] = set()

        while True:
            data = await self._request_json(
                client,
                "GET",
                "/v1/me/shows",
                params={"limit": limit, "offset": offset},
            )
            items = data.get("items") or []
            if not items:
                break

            for item in items:
                if not isinstance(item, dict):
                    continue
                raw_show = item.get("show")
                if not isinstance(raw_show, dict) or not raw_show.get("id"):
                    continue
                show_id = str(raw_show["id"])
                if show_id in seen_ids:
                    continue
                seen_ids.add(show_id)
                shows.append(
                    Show(
                        id=show_id,
                        name=str(raw_show.get("name") or "Untitled Podcast"),
                        publisher=str(raw_show.get("publisher") or ""),
                        description=str(raw_show.get("description") or ""),
                        image_url=_pick_image_url(raw_show.get("images")),
                        external_url=str((raw_show.get("external_urls") or {}).get("spotify") or ""),
                        total_episodes=int(raw_show.get("total_episodes") or 0),
                        added_at=str(item.get("added_at") or ""),
                    )
                )

            if not data.get("next"):
                break
            offset += len(items)

        return shows

    async def fetch_latest_episodes_for_shows(self, shows: Sequence[Show]) -> list[Episode]:
        """Fetch latest episodes per show using GET /v1/shows/{id}/episodes with bounded concurrency."""
        if not shows:
            return []

        if self._external_client is not None:
            return await self._fetch_episodes_with_client(self._external_client, shows)

        async with httpx.AsyncClient(base_url=SPOTIFY_API_BASE_URL, timeout=20.0) as client:
            return await self._fetch_episodes_with_client(client, shows)

    async def _fetch_episodes_with_client(
        self, client: httpx.AsyncClient, shows: Sequence[Show]
    ) -> list[Episode]:
        semaphore = asyncio.Semaphore(self.max_concurrency)

        async def _fetch_one(show: Show) -> list[Episode]:
            params: dict[str, Any] = {"limit": self.episodes_per_show}
            if self.market:
                params["market"] = self.market

            async with semaphore:
                data = await self._request_json(
                    client,
                    "GET",
                    f"/v1/shows/{show.id}/episodes",
                    params=params,
                )

            result: list[Episode] = []
            for raw_ep in data.get("items") or []:
                if not isinstance(raw_ep, dict) or not raw_ep.get("id"):
                    continue
                raw_resume = raw_ep.get("resume_point")
                has_resume = isinstance(raw_resume, dict)
                resume = raw_resume if has_resume else {}
                result.append(
                    Episode(
                        id=str(raw_ep["id"]),
                        show_id=show.id,
                        name=str(raw_ep.get("name") or "Untitled Episode"),
                        description=str(raw_ep.get("description") or ""),
                        release_date=str(raw_ep.get("release_date") or ""),
                        release_date_precision=str(raw_ep.get("release_date_precision") or "day"),
                        duration_ms=int(raw_ep.get("duration_ms") or 0),
                        image_url=_pick_image_url(raw_ep.get("images")) or show.image_url,
                        external_url=str((raw_ep.get("external_urls") or {}).get("spotify") or ""),
                        fully_played=bool(resume.get("fully_played", False)),
                        resume_position_ms=int(resume.get("resume_position_ms") or 0),
                        has_resume_point=has_resume,
                        show_name=show.name,
                        show_publisher=show.publisher,
                        show_image_url=show.image_url,
                    )
                )
            return result

        batches = await asyncio.gather(*(_fetch_one(show) for show in shows))
        episodes: list[Episode] = []
        for batch in batches:
            episodes.extend(batch)
        return episodes

    async def save_episode_to_library(self, episode_id: str) -> None:
        """Add an episode to the user's 'Your Episodes' library (requires user-library-modify)."""
        episode_uri = f"spotify:episode:{episode_id}"

        async def _save(client: httpx.AsyncClient) -> None:
            try:
                await self._request_json(
                    client,
                    "PUT",
                    "/v1/me/library",
                    params={"uris": episode_uri},
                )
            except SpotifyAPIError as exc:
                if exc.status_code == 404:
                    await self._request_json(
                        client,
                        "PUT",
                        "/v1/me/episodes",
                        params={"ids": episode_id},
                    )
                elif exc.status_code == 403:
                    raise SpotifyAPIError(
                        "Missing 'user-library-modify' scope. Re-mint your token or reconnect Spotify with user-library-modify.",
                        status_code=403,
                    ) from exc
                else:
                    raise

        if self._external_client is not None:
            await _save(self._external_client)
            return

        async with httpx.AsyncClient(base_url=SPOTIFY_API_BASE_URL, timeout=20.0) as client:
            await _save(client)

    async def remove_episode_from_library(self, episode_id: str) -> None:
        """Remove an episode from the user's 'Your Episodes' library (requires user-library-modify)."""
        episode_uri = f"spotify:episode:{episode_id}"

        async def _remove(client: httpx.AsyncClient) -> None:
            try:
                await self._request_json(
                    client,
                    "DELETE",
                    "/v1/me/library",
                    params={"uris": episode_uri},
                )
            except SpotifyAPIError as exc:
                if exc.status_code == 404:
                    await self._request_json(
                        client,
                        "DELETE",
                        "/v1/me/episodes",
                        params={"ids": episode_id},
                    )
                elif exc.status_code == 403:
                    raise SpotifyAPIError(
                        "Missing 'user-library-modify' scope. Re-mint your token or reconnect Spotify with user-library-modify.",
                        status_code=403,
                    ) from exc
                else:
                    raise

        if self._external_client is not None:
            await _remove(self._external_client)
            return

        async with httpx.AsyncClient(base_url=SPOTIFY_API_BASE_URL, timeout=20.0) as client:
            await _remove(client)

    async def play_episode(
        self,
        episode_id: str,
        *,
        position_ms: int | None = None,
    ) -> str:
        """Start playing an episode on the user's Spotify Connect device.

        Requires Spotify Premium and the ``user-modify-playback-state`` scope
        (plus ``user-read-playback-state`` for automatic fallback device discovery).
        Returns the target device name if discovered, or an empty string.
        """
        payload: dict[str, Any] = {"uris": [f"spotify:episode:{episode_id}"]}
        if position_ms is not None and position_ms > 0:
            payload["position_ms"] = int(position_ms)

        async def _play(client: httpx.AsyncClient) -> str:
            try:
                await self._request_json(
                    client,
                    "PUT",
                    "/v1/me/player/play",
                    json_body=payload,
                )
                return ""
            except SpotifyAPIError as exc:
                if exc.status_code == 403:
                    raise _playback_forbidden_error(exc, episode_id) from exc

                if exc.status_code != 404:
                    raise

                # 404 NO_ACTIVE_DEVICE: look up available Spotify Connect devices and retry
                try:
                    devices_resp = await self._request_json(
                        client,
                        "GET",
                        "/v1/me/player/devices",
                    )
                except SpotifyAPIError:
                    devices_resp = {}

                devices = [
                    d
                    for d in (devices_resp.get("devices") or [])
                    if isinstance(d, dict) and d.get("id") and not d.get("is_restricted")
                ]
                if not devices:
                    raise SpotifyAPIError(
                        "No active Spotify device found. Open Spotify on your phone, browser, or desktop app first.",
                        status_code=404,
                    ) from exc

                # Prefer an already-active device if present, otherwise pick the first available
                target = next((d for d in devices if d.get("is_active")), devices[0])
                device_id = str(target["id"])
                device_name = str(target.get("name") or "")

                try:
                    await self._request_json(
                        client,
                        "PUT",
                        "/v1/me/player/play",
                        params={"device_id": device_id},
                        json_body=payload,
                    )
                except SpotifyAPIError as retry_exc:
                    if retry_exc.status_code == 403:
                        raise _playback_forbidden_error(retry_exc, episode_id) from retry_exc
                    raise
                return device_name

        if self._external_client is not None:
            return await _play(self._external_client)

        async with httpx.AsyncClient(base_url=SPOTIFY_API_BASE_URL, timeout=20.0) as client:
            return await _play(client)

    async def fetch_saved_episodes(self) -> list[Episode]:
        """Paginate GET /v1/me/episodes to fetch the user's 'Your Episodes' playlist."""
        if self._external_client is not None:
            return await self._fetch_saved_episodes_with_client(self._external_client)

        async with httpx.AsyncClient(base_url=SPOTIFY_API_BASE_URL, timeout=20.0) as client:
            return await self._fetch_saved_episodes_with_client(client)

    async def _fetch_saved_episodes_with_client(self, client: httpx.AsyncClient) -> list[Episode]:
        episodes: list[Episode] = []
        seen_ids: set[str] = set()
        limit = 50
        offset = 0

        while True:
            params: dict[str, Any] = {"limit": limit, "offset": offset}
            if self.market:
                params["market"] = self.market

            data = await self._request_json(client, "GET", "/v1/me/episodes", params=params)
            items = data.get("items") or []
            if not items:
                break

            for item in items:
                if not isinstance(item, dict):
                    continue
                raw_ep = item.get("episode")
                if not isinstance(raw_ep, dict) or not raw_ep.get("id"):
                    continue
                ep_id = str(raw_ep["id"])
                if ep_id in seen_ids:
                    continue
                seen_ids.add(ep_id)

                raw_show = raw_ep.get("show") or {}
                show_image = _pick_image_url(raw_show.get("images"))
                raw_resume = raw_ep.get("resume_point")
                has_resume = isinstance(raw_resume, dict)
                resume = raw_resume if has_resume else {}

                episodes.append(
                    Episode(
                        id=ep_id,
                        show_id=str(raw_show.get("id") or ""),
                        name=str(raw_ep.get("name") or "Untitled Episode"),
                        description=str(raw_ep.get("description") or ""),
                        release_date=str(raw_ep.get("release_date") or ""),
                        release_date_precision=str(raw_ep.get("release_date_precision") or "day"),
                        duration_ms=int(raw_ep.get("duration_ms") or 0),
                        image_url=_pick_image_url(raw_ep.get("images")) or show_image,
                        external_url=str((raw_ep.get("external_urls") or {}).get("spotify") or ""),
                        fully_played=bool(resume.get("fully_played", False)),
                        resume_position_ms=int(resume.get("resume_position_ms") or 0),
                        has_resume_point=has_resume,
                        saved_to_episodes=True,
                        added_at=str(item.get("added_at") or ""),
                        show_name=str(raw_show.get("name") or "Podcast"),
                        show_publisher=str(raw_show.get("publisher") or ""),
                        show_image_url=show_image,
                    )
                )

            if not data.get("next"):
                break
            offset += len(items)

        return episodes

    async def _fetch_saved_episode_ids(
        self, client: httpx.AsyncClient, episode_ids: Sequence[str]
    ) -> set[str]:
        """Check which episodes are already in the user's 'Your Episodes' library."""
        if not episode_ids:
            return set()

        unique_ids = list(dict.fromkeys(episode_ids))
        chunk_size = 30
        chunks = [unique_ids[i : i + chunk_size] for i in range(0, len(unique_ids), chunk_size)]
        semaphore = asyncio.Semaphore(self.max_concurrency)

        async def _check_chunk(chunk: list[str]) -> set[str]:
            uris = ",".join(f"spotify:episode:{ep_id}" for ep_id in chunk)
            async with semaphore:
                try:
                    result = await self._request_json(
                        client,
                        "GET",
                        "/v1/me/library/contains",
                        params={"uris": uris},
                    )
                except SpotifyAPIError as exc:
                    if exc.status_code == 404:
                        # Fallback to legacy endpoint if unified endpoint is unavailable
                        result = await self._request_json(
                            client,
                            "GET",
                            "/v1/me/episodes/contains",
                            params={"ids": ",".join(chunk)},
                        )
                    else:
                        logger.warning("Could not check saved episodes state: %s", exc)
                        return set()

            if not isinstance(result, list):
                return set()
            return {
                ep_id
                for ep_id, is_saved in zip(chunk, result)
                if bool(is_saved)
            }

        sets = await asyncio.gather(*(_check_chunk(c) for c in chunks))
        saved: set[str] = set()
        for subset in sets:
            saved.update(subset)
        return saved

    async def fetch_library(self) -> tuple[list[Show], list[Episode]]:
        """Fetch all followed shows, their recent episodes, and saved 'Your Episodes' status."""
        if self._external_client is not None:
            shows = await self._fetch_followed_shows_with_client(self._external_client, 50, 0)
            episodes = await self._fetch_episodes_with_client(self._external_client, shows)
            saved_ids = await self._fetch_saved_episode_ids(
                self._external_client, [ep.id for ep in episodes]
            )
            for ep in episodes:
                ep.saved_to_episodes = ep.id in saved_ids
            return shows, episodes

        async with httpx.AsyncClient(base_url=SPOTIFY_API_BASE_URL, timeout=20.0) as client:
            shows = await self._fetch_followed_shows_with_client(client, 50, 0)
            episodes = await self._fetch_episodes_with_client(client, shows)
            saved_ids = await self._fetch_saved_episode_ids(client, [ep.id for ep in episodes])
            for ep in episodes:
                ep.saved_to_episodes = ep.id in saved_ids
            return shows, episodes

"""Fetchers for multi-platform Top 20 podcast charts (Spotify, Apple Podcasts, Pocket Casts)."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import Any

import httpx

from app.models import ChartEntry
from app.spotify.mock import _svg_data_uri

SPOTIFY_CHARTS_TOP_URL = "https://podcastcharts.byspotify.com/api/charts/top-podcasts"
SPOTIFY_CHARTS_TRENDING_URL = "https://podcastcharts.byspotify.com/api/charts/trending"
APPLE_CHARTS_URL_TEMPLATE = "https://rss.marketingtools.apple.com/api/v2/{region}/podcasts/top/{limit}/podcasts.json"
POCKETCASTS_TRENDING_URL = "https://lists.pocketcasts.com/trending.json"
POCKETCASTS_POPULAR_URL = "https://lists.pocketcasts.com/popular.json"

CHART_REGIONS = ("gb", "us")

# Canonical source definitions for the Charts tab switcher
CHART_SOURCES: tuple[dict[str, str], ...] = (
    {
        "id": "spotify_top",
        "label": "Spotify Top 20",
        "source_name": "Spotify Podcast Charts",
        "left_key": "gb",
        "left_title": "United Kingdom — Top 20",
        "left_subtitle": "Spotify Top 20 Podcasts",
        "left_icon": "🇬🇧",
        "right_key": "us",
        "right_title": "United States — Top 20",
        "right_subtitle": "Spotify Top 20 Podcasts",
        "right_icon": "🇺🇸",
    },
    {
        "id": "spotify_trending",
        "label": "Spotify Trending",
        "source_name": "Spotify Trending Charts",
        "left_key": "spotify_trending_gb",
        "left_title": "United Kingdom — Trending",
        "left_subtitle": "Spotify Fastest-Rising Shows",
        "left_icon": "🇬🇧",
        "right_key": "spotify_trending_us",
        "right_title": "United States — Trending",
        "right_subtitle": "Spotify Fastest-Rising Shows",
        "right_icon": "🇺🇸",
    },
    {
        "id": "apple",
        "label": "Apple Podcasts",
        "source_name": "Apple Podcasts Top Charts",
        "left_key": "apple_gb",
        "left_title": "United Kingdom — Top 20",
        "left_subtitle": "Apple Podcasts Top 20",
        "left_icon": "🇬🇧",
        "right_key": "apple_us",
        "right_title": "United States — Top 20",
        "right_subtitle": "Apple Podcasts Top 20",
        "right_icon": "🇺🇸",
    },
    {
        "id": "pocketcasts",
        "label": "Pocket Casts",
        "source_name": "Pocket Casts Discover Charts",
        "left_key": "pocketcasts_trending",
        "left_title": "Trending Now",
        "left_subtitle": "Pocket Casts Hourly Trending",
        "left_icon": "🔥",
        "right_key": "pocketcasts_popular",
        "right_title": "Most Popular",
        "right_subtitle": "Pocket Casts Top Listeners",
        "right_icon": "⭐",
    },
)

CHART_SOURCES_BY_ID: dict[str, dict[str, str]] = {src["id"]: src for src in CHART_SOURCES}


class ChartsFetchError(Exception):
    """Raised when podcast charts cannot be fetched or parsed."""


def _extract_show_id(show_uri: str) -> str:
    # Expected format: "spotify:show:<id>"
    parts = show_uri.split(":")
    if len(parts) == 3 and parts[1] == "show":
        return parts[2].strip()
    return ""


def _parse_spotify_chart_payload(chart_key: str, payload: Any, limit: int = 20) -> list[ChartEntry]:
    if not isinstance(payload, list):
        raise ChartsFetchError(f"Unexpected Spotify chart payload format for '{chart_key}'.")

    now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
    entries: list[ChartEntry] = []

    for index, item in enumerate(payload[:limit], start=1):
        if not isinstance(item, dict):
            continue
        show_uri = str(item.get("showUri") or "").strip()
        show_id = _extract_show_id(show_uri)
        external_url = f"https://open.spotify.com/show/{show_id}" if show_id else ""
        rank_move = str(item.get("chartRankMove") or "UNCHANGED").strip().upper()
        if rank_move not in {"UP", "DOWN", "UNCHANGED", "NEW"}:
            rank_move = "UNCHANGED"

        entries.append(
            ChartEntry(
                region=chart_key.lower(),
                rank=index,
                show_id=show_id,
                show_uri=show_uri,
                show_name=str(item.get("showName") or "Untitled Podcast"),
                publisher=str(item.get("showPublisher") or ""),
                description=str(item.get("showDescription") or ""),
                image_url=str(item.get("showImageUrl") or ""),
                external_url=external_url,
                rank_move=rank_move,
                fetched_at=now_iso,
            )
        )

    return entries


def _parse_apple_chart_payload(chart_key: str, payload: Any, limit: int = 20) -> list[ChartEntry]:
    feed = payload.get("feed") if isinstance(payload, dict) else None
    results = feed.get("results") if isinstance(feed, dict) else None
    if not isinstance(results, list):
        raise ChartsFetchError(f"Unexpected Apple Podcasts payload format for '{chart_key}'.")

    now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
    entries: list[ChartEntry] = []

    for index, item in enumerate(results[:limit], start=1):
        if not isinstance(item, dict):
            continue
        genres = [
            str(g.get("name")).strip()
            for g in (item.get("genres") or [])
            if isinstance(g, dict) and g.get("name")
        ]
        artwork = str(item.get("artworkUrl100") or "").strip()
        if "100x100bb" in artwork:
            artwork = artwork.replace("100x100bb", "200x200bb")

        entries.append(
            ChartEntry(
                region=chart_key.lower(),
                rank=index,
                show_id="",
                show_uri=f"apple:podcast:{item.get('id') or ''}",
                show_name=str(item.get("name") or "Untitled Podcast"),
                publisher=str(item.get("artistName") or ""),
                description=" · ".join(genres),
                image_url=artwork,
                external_url=str(item.get("url") or ""),
                rank_move="UNCHANGED",
                fetched_at=now_iso,
            )
        )

    return entries


def _parse_pocketcasts_chart_payload(chart_key: str, payload: Any, limit: int = 20) -> list[ChartEntry]:
    podcasts = payload.get("podcasts") if isinstance(payload, dict) else None
    if not isinstance(podcasts, list):
        raise ChartsFetchError(f"Unexpected Pocket Casts payload format for '{chart_key}'.")

    now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
    entries: list[ChartEntry] = []

    for index, item in enumerate(podcasts[:limit], start=1):
        if not isinstance(item, dict):
            continue
        uuid = str(item.get("uuid") or "").strip()
        image_url = (
            f"https://static.pocketcasts.com/discover/images/webp/200/{uuid}.webp"
            if uuid
            else ""
        )
        external_url = (
            f"https://pca.st/podcast/{uuid}"
            if uuid
            else str(item.get("website") or "").strip()
        )
        entries.append(
            ChartEntry(
                region=chart_key.lower(),
                rank=index,
                show_id="",
                show_uri=f"pocketcasts:podcast:{uuid}" if uuid else "",
                show_name=str(item.get("title") or "Untitled Podcast"),
                publisher=str(item.get("author") or ""),
                description=str(item.get("description") or ""),
                image_url=image_url,
                external_url=external_url,
                rank_move="UNCHANGED",
                fetched_at=now_iso,
            )
        )

    return entries


class ChartsClient:
    """Fetches public Top 20 charts from Spotify (Top & Trending), Apple Podcasts, and Pocket Casts."""

    def __init__(
        self,
        *,
        limit: int = 20,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self.limit = limit
        self._external_client = http_client

    async def _get_json(
        self,
        client: httpx.AsyncClient,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        label: str,
    ) -> Any:
        headers = {
            "Accept": "application/json",
            "User-Agent": "TopPodcastTracker/0.1 (+personal-dashboard)",
        }
        try:
            response = await client.get(url, params=params, headers=headers)
        except httpx.HTTPError as exc:
            raise ChartsFetchError(f"Could not reach {label}: {exc}") from exc

        if response.status_code >= 400:
            raise ChartsFetchError(f"{label} returned HTTP {response.status_code}.")

        try:
            return response.json()
        except ValueError as exc:
            raise ChartsFetchError(f"Invalid JSON returned from {label}.") from exc

    async def _fetch_spotify_top(self, client: httpx.AsyncClient, region: str) -> list[ChartEntry]:
        region_code = region.strip().lower()
        payload = await self._get_json(
            client,
            SPOTIFY_CHARTS_TOP_URL,
            params={"region": region_code},
            label=f"podcastcharts.byspotify.com ({region_code.upper()})",
        )
        return _parse_spotify_chart_payload(region_code, payload, limit=self.limit)

    async def _fetch_spotify_trending(self, client: httpx.AsyncClient, region: str) -> list[ChartEntry]:
        region_code = region.strip().lower()
        payload = await self._get_json(
            client,
            SPOTIFY_CHARTS_TRENDING_URL,
            params={"region": region_code},
            label=f"Spotify Trending ({region_code.upper()})",
        )
        return _parse_spotify_chart_payload(
            f"spotify_trending_{region_code}", payload, limit=self.limit
        )

    async def _fetch_apple(self, client: httpx.AsyncClient, region: str) -> list[ChartEntry]:
        region_code = region.strip().lower()
        url = APPLE_CHARTS_URL_TEMPLATE.format(region=region_code, limit=self.limit)
        payload = await self._get_json(
            client,
            url,
            label=f"Apple Podcasts ({region_code.upper()})",
        )
        return _parse_apple_chart_payload(f"apple_{region_code}", payload, limit=self.limit)

    async def _fetch_pocketcasts(
        self, client: httpx.AsyncClient, chart_key: str, url: str, label: str
    ) -> list[ChartEntry]:
        payload = await self._get_json(client, url, label=label)
        return _parse_pocketcasts_chart_payload(chart_key, payload, limit=self.limit)

    async def fetch_region(self, region: str) -> list[ChartEntry]:
        if self._external_client is not None:
            return await self._fetch_spotify_top(self._external_client, region)
        async with httpx.AsyncClient(timeout=15.0, follow_redirects=True) as client:
            return await self._fetch_spotify_top(client, region)

    async def fetch_uk_and_us(self) -> dict[str, list[ChartEntry]]:
        """Fetch Spotify Top 20 UK & US charts."""
        results: dict[str, list[ChartEntry]] = {}
        errors: list[str] = []

        for region in CHART_REGIONS:
            try:
                results[region] = await self.fetch_region(region)
            except ChartsFetchError as exc:
                errors.append(str(exc))

        if not results and errors:
            raise ChartsFetchError(" | ".join(errors))
        return results

    async def fetch_all_charts(self) -> dict[str, list[ChartEntry]]:
        """Fetch Spotify Top 20, Spotify Trending, Apple Podcasts, and Pocket Casts concurrently."""

        async def _run(client: httpx.AsyncClient) -> dict[str, list[ChartEntry]]:
            tasks: list[tuple[str, Any]] = [
                ("gb", self._fetch_spotify_top(client, "gb")),
                ("us", self._fetch_spotify_top(client, "us")),
                ("spotify_trending_gb", self._fetch_spotify_trending(client, "gb")),
                ("spotify_trending_us", self._fetch_spotify_trending(client, "us")),
                ("apple_gb", self._fetch_apple(client, "gb")),
                ("apple_us", self._fetch_apple(client, "us")),
                (
                    "pocketcasts_trending",
                    self._fetch_pocketcasts(
                        client, "pocketcasts_trending", POCKETCASTS_TRENDING_URL, "Pocket Casts Trending"
                    ),
                ),
                (
                    "pocketcasts_popular",
                    self._fetch_pocketcasts(
                        client, "pocketcasts_popular", POCKETCASTS_POPULAR_URL, "Pocket Casts Popular"
                    ),
                ),
            ]
            settled = await asyncio.gather(*(coro for _, coro in tasks), return_exceptions=True)

            results: dict[str, list[ChartEntry]] = {}
            errors: list[str] = []
            for (key, _), outcome in zip(tasks, settled):
                if isinstance(outcome, Exception):
                    errors.append(str(outcome))
                else:
                    results[key] = outcome

            if not results and errors:
                raise ChartsFetchError(" | ".join(errors))
            return results

        if self._external_client is not None:
            return await _run(self._external_client)
        async with httpx.AsyncClient(timeout=15.0, follow_redirects=True) as client:
            return await _run(client)


class MockChartsClient:
    """Realistic mock charts across Spotify Top, Spotify Trending, Apple Podcasts, and Pocket Casts."""

    def __init__(self, limit: int = 20) -> None:
        self.limit = limit

    async def fetch_uk_and_us(self) -> dict[str, list[ChartEntry]]:
        all_charts = await self.fetch_all_charts()
        return {"gb": all_charts["gb"], "us": all_charts["us"]}

    async def fetch_all_charts(self) -> dict[str, list[ChartEntry]]:
        now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")

        uk_raw = [
            ("The Rest Is Politics", "Goalhanger", "UNCHANGED", "1Ysx8g1Iw42gVANiUVzsZC", "#1e3a8a", "#3b82f6"),
            ("The Joe Rogan Experience", "Joe Rogan", "UP", "4rOoJ6Egrf8K2IrywzwOMk", "#1f2937", "#4b5563"),
            ("The Diary Of A CEO with Steven Bartlett", "FlightStory", "UNCHANGED", "7iQXmUT7XGuZSzAMjoNWlX", "#111827", "#6b7280"),
            ("The Rest Is History", "Goalhanger", "UP", "7Cvsbcjhtur7nplC148TWy", "#7c2d12", "#ea580c"),
            ("Parenting Hell with Rob Beckett and Josh Widdicombe", "Keep It Light Media", "DOWN", "7227319", "#701a75", "#d946ef"),
            ("The Rest Is Football", "Goalhanger", "UP", "uk_show_06", "#065f46", "#10b981"),
            ("Off Menu with Ed Gamble and James Acaster", "Plosive", "UNCHANGED", "uk_show_07", "#9a3412", "#f59e0b"),
            ("The News Agents", "Global", "UP", "uk_show_08", "#0f172a", "#0284c7"),
            ("Sh**ged Married Annoyed", "Avalon", "DOWN", "uk_show_09", "#831843", "#ec4899"),
            ("The Louis Theroux Podcast", "Spotify Studios", "NEW", "uk_show_10", "#312e81", "#6366f1"),
            ("No Such Thing As A Fish", "QI", "UNCHANGED", "uk_show_11", "#164e63", "#06b6d4"),
            ("The Rest Is Entertainment", "Goalhanger", "UP", "uk_show_12", "#4c1d95", "#8b5cf6"),
            ("My Therapist Ghosted Me", "Vogue & Joanne", "DOWN", "uk_show_13", "#9d174d", "#f43f5e"),
            ("The High Performance Podcast", "Jake Humphrey", "UNCHANGED", "uk_show_14", "#14532d", "#22c55e"),
            ("Help I Sexted My Boss", "Audio Always", "UP", "uk_show_15", "#78350f", "#f97316"),
            ("Newscast", "BBC", "UNCHANGED", "uk_show_16", "#7f1d1d", "#ef4444"),
            ("Desert Island Discs", "BBC Radio 4", "UP", "uk_show_17", "#1e293b", "#38bdf8"),
            ("Darknet Diaries", "Jack Rhysider", "NEW", "4XPl3uEEL9hvqMkoZrzbx5", "#18181b", "#dc2626"),
            ("Acquired", "Ben Gilbert and David Rosenthal", "UP", "7Fj0XEuUQLUqoMZQdsLXqp", "#064e3b", "#10b981"),
            ("Global News Podcast", "BBC World Service", "UNCHANGED", "uk_show_20", "#1e3a8a", "#0ea5e9"),
        ]

        us_raw = [
            ("The Joe Rogan Experience", "Joe Rogan", "UNCHANGED", "4rOoJ6Egrf8K2IrywzwOMk", "#1f2937", "#4b5563"),
            ("This Past Weekend w/ Theo Von", "Theo Von", "UP", "us_show_02", "#78350f", "#f59e0b"),
            ("Crime Junkie", "audiochuck", "UNCHANGED", "us_show_03", "#7f1d1d", "#ef4444"),
            ("The Daily", "The New York Times", "UP", "us_show_04", "#0f172a", "#475569"),
            ("Call Her Daddy", "Alex Cooper", "DOWN", "us_show_05", "#831843", "#ec4899"),
            ("The Diary Of A CEO with Steven Bartlett", "FlightStory", "UP", "7iQXmUT7XGuZSzAMjoNWlX", "#111827", "#6b7280"),
            ("Huberman Lab", "Scicomm Media", "UNCHANGED", "us_show_07", "#064e3b", "#14b8a6"),
            ("Hard Fork", "The New York Times", "NEW", "44fllMHilHJH2i0hrASy74", "#4c1d95", "#a855f7"),
            ("SmartLess", "Wondery", "DOWN", "us_show_09", "#1e3a8a", "#60a5fa"),
            ("Armchair Expert with Dax Shepard", "Wondery", "UNCHANGED", "us_show_10", "#7c2d12", "#fb923c"),
            ("Acquired", "Ben Gilbert and David Rosenthal", "UP", "7Fj0XEuUQLUqoMZQdsLXqp", "#064e3b", "#10b981"),
            ("New Heights with Jason & Travis Kelce", "Wondery", "UP", "us_show_12", "#14532d", "#22c55e"),
            ("Conan O'Brien Needs A Friend", "Team Coco", "UNCHANGED", "us_show_13", "#9a3412", "#f97316"),
            ("Up First from NPR", "NPR", "DOWN", "us_show_14", "#1e40af", "#3b82f6"),
            ("Lex Fridman Podcast", "Lex Fridman", "UNCHANGED", "us_show_15", "#18181b", "#52525b"),
            ("Morbid", "Wondery", "UP", "us_show_16", "#3b0764", "#9333ea"),
            ("Rotten Mango", "Stephanie Soo", "DOWN", "us_show_17", "#881337", "#fb7185"),
            ("Stuff You Should Know", "iHeartPodcasts", "UNCHANGED", "us_show_18", "#0c4a6e", "#0284c7"),
            ("The Rest Is History", "Goalhanger", "NEW", "7Cvsbcjhtur7nplC148TWy", "#7c2d12", "#ea580c"),
            ("Planet Money", "NPR", "UNCHANGED", "us_show_20", "#166534", "#4ade80"),
        ]

        trending_uk_raw = [
            ("Always On with Marina Hyde", "Goalhanger", "NEW", "trend_uk_01", "#312e81", "#6366f1"),
            ("Fin vs History", "Fin Taylor & Horatio Gould", "UP", "trend_uk_02", "#7c2d12", "#f59e0b"),
            ("The Rest Is Science", "Goalhanger", "UP", "trend_uk_03", "#065f46", "#10b981"),
            ("The Rest Is History", "Goalhanger", "UNCHANGED", "7Cvsbcjhtur7nplC148TWy", "#7c2d12", "#ea580c"),
            ("Darknet Diaries", "Jack Rhysider", "UP", "4XPl3uEEL9hvqMkoZrzbx5", "#18181b", "#dc2626"),
        ]

        trending_us_raw = [
            ("Machine Gods", "NPR", "NEW", "trend_us_01", "#0c4a6e", "#0284c7"),
            ("Paper Trail", "ProPublica", "UP", "trend_us_02", "#7f1d1d", "#ef4444"),
            ("Hard Fork", "The New York Times", "UP", "44fllMHilHJH2i0hrASy74", "#4c1d95", "#a855f7"),
            ("Acquired", "Ben Gilbert and David Rosenthal", "UNCHANGED", "7Fj0XEuUQLUqoMZQdsLXqp", "#064e3b", "#10b981"),
            ("Search Engine", "PJ Vogt", "NEW", "trend_us_05", "#14532d", "#22c55e"),
        ]

        apple_uk_raw = [
            ("The Rest Is History", "Goalhanger", "History", "https://podcasts.apple.com/gb/podcast/id1537788786", "#7c2d12", "#ea580c"),
            ("No Such Thing As A Fish", "No Such Thing As A Fish", "Comedy · Science", "https://podcasts.apple.com/gb/podcast/id840986946", "#164e63", "#06b6d4"),
            ("The News Agents", "Global", "News", "https://podcasts.apple.com/gb/podcast/id1640878689", "#0f172a", "#0284c7"),
            ("In Our Time", "BBC Radio 4", "History · Science", "https://podcasts.apple.com/gb/podcast/id73330895", "#1e3a8a", "#3b82f6"),
            ("The Rest Is Politics", "Goalhanger", "News · Politics", "https://podcasts.apple.com/gb/podcast/id1611374685", "#1e3a8a", "#60a5fa"),
        ]

        apple_us_raw = [
            ("The Daily", "The New York Times", "News", "https://podcasts.apple.com/us/podcast/id1200361736", "#0f172a", "#475569"),
            ("Hard Fork", "The New York Times", "Technology", "https://podcasts.apple.com/us/podcast/id1528594034", "#4c1d95", "#a855f7"),
            ("99% Invisible", "SiriusXM Podcasts", "Design · Arts", "https://podcasts.apple.com/us/podcast/id394775318", "#9a3412", "#f59e0b"),
            ("Radiolab", "WNYC Studios", "Science", "https://podcasts.apple.com/us/podcast/id152249110", "#065f46", "#10b981"),
            ("Acquired", "Ben Gilbert and David Rosenthal", "Business · Technology", "https://podcasts.apple.com/us/podcast/id1050462261", "#064e3b", "#10b981"),
        ]

        pc_trending_raw = [
            ("A Great Book with Barack Obama", "Higher Ground", "Revisiting six timeless books with leading writers and thinkers.", "https://pca.st/podcast/mock-obama", "#1e3a8a", "#3b82f6"),
            ("Machine Gods", "NPR", "How AI systems are reshaping science, power, and everyday work.", "https://pca.st/podcast/mock-machine-gods", "#0c4a6e", "#0284c7"),
            ("The Rest Is Science", "Goalhanger", "Big scientific questions unpacked with clarity and humour.", "https://pca.st/podcast/mock-science", "#065f46", "#10b981"),
            ("Paper Trail", "ProPublica", "Investigative reporting following the documents behind major stories.", "https://pca.st/podcast/mock-paper-trail", "#7f1d1d", "#ef4444"),
            ("The Rest Is History", "Goalhanger", "Tom Holland and Dominic Sandbrook interrogate the past.", "https://pca.st/podcast/mock-trih", "#7c2d12", "#ea580c"),
        ]

        pc_popular_raw = [
            ("This American Life", "This American Life", "Weekly public radio storytelling on unexpected themes.", "https://pca.st/podcast/mock-tal", "#831843", "#ec4899"),
            ("Radiolab", "WNYC Studios", "Curiosity-driven journalism about science and philosophy.", "https://pca.st/podcast/mock-radiolab", "#065f46", "#10b981"),
            ("Stuff You Should Know", "iHeartPodcasts", "How everything from chaos theory to champagne works.", "https://pca.st/podcast/mock-sysk", "#0c4a6e", "#0284c7"),
            ("Freakonomics Radio", "Freakonomics Radio", "Discovering the hidden side of everything.", "https://pca.st/podcast/mock-freak", "#14532d", "#22c55e"),
            ("Darknet Diaries", "Jack Rhysider", "True stories from the dark side of the Internet.", "https://pca.st/podcast/mock-darknet", "#18181b", "#dc2626"),
        ]

        def _build_spotify(chart_key: str, items: list[tuple[str, str, str, str, str, str]]) -> list[ChartEntry]:
            entries: list[ChartEntry] = []
            for rank, (name, pub, move, show_id, c1, c2) in enumerate(items[: self.limit], start=1):
                initials = "".join(w[0] for w in name.split()[:2]).upper()
                entries.append(
                    ChartEntry(
                        region=chart_key,
                        rank=rank,
                        show_id=show_id,
                        show_uri=f"spotify:show:{show_id}",
                        show_name=name,
                        publisher=pub,
                        description=f"Charting podcast hosted by {pub}.",
                        image_url=_svg_data_uri(initials, c1, c2),
                        external_url=f"https://open.spotify.com/show/{show_id}",
                        rank_move=move,
                        fetched_at=now_iso,
                    )
                )
            return entries

        def _build_external(chart_key: str, items: list[tuple[str, str, str, str, str, str]]) -> list[ChartEntry]:
            entries: list[ChartEntry] = []
            for rank, (name, pub, desc, ext_url, c1, c2) in enumerate(items[: self.limit], start=1):
                initials = "".join(w[0] for w in name.split()[:2]).upper()
                entries.append(
                    ChartEntry(
                        region=chart_key,
                        rank=rank,
                        show_id="",
                        show_uri="",
                        show_name=name,
                        publisher=pub,
                        description=desc,
                        image_url=_svg_data_uri(initials, c1, c2),
                        external_url=ext_url,
                        rank_move="UNCHANGED",
                        fetched_at=now_iso,
                    )
                )
            return entries

        return {
            "gb": _build_spotify("gb", uk_raw),
            "us": _build_spotify("us", us_raw),
            "spotify_trending_gb": _build_spotify("spotify_trending_gb", trending_uk_raw),
            "spotify_trending_us": _build_spotify("spotify_trending_us", trending_us_raw),
            "apple_gb": _build_external("apple_gb", apple_uk_raw),
            "apple_us": _build_external("apple_us", apple_us_raw),
            "pocketcasts_trending": _build_external("pocketcasts_trending", pc_trending_raw),
            "pocketcasts_popular": _build_external("pocketcasts_popular", pc_popular_raw),
        }

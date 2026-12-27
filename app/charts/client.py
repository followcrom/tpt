"""Fetcher for Spotify Top 20 UK (gb) & US (us) podcast charts."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import httpx

from app.models import ChartEntry
from app.spotify.mock import _svg_data_uri

SPOTIFY_CHARTS_TOP_URL = "https://podcastcharts.byspotify.com/api/charts/top-podcasts"
CHART_REGIONS = ("gb", "us")


class ChartsFetchError(Exception):
    """Raised when podcast charts cannot be fetched or parsed."""


def _extract_show_id(show_uri: str) -> str:
    # Expected format: "spotify:show:<id>"
    parts = show_uri.split(":")
    if len(parts) == 3 and parts[1] == "show":
        return parts[2].strip()
    return ""


def _parse_chart_payload(region: str, payload: Any, limit: int = 20) -> list[ChartEntry]:
    if not isinstance(payload, list):
        raise ChartsFetchError(f"Unexpected chart payload format for region '{region}'.")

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
                region=region.lower(),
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


class ChartsClient:
    """Fetches Spotify's public Top Podcasts charts for UK (gb) and US (us)."""

    def __init__(
        self,
        *,
        limit: int = 20,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self.limit = limit
        self._external_client = http_client

    async def fetch_region(self, region: str) -> list[ChartEntry]:
        region_code = region.strip().lower()
        params = {"region": region_code}
        headers = {
            "Accept": "application/json",
            "User-Agent": "TopPodcastTracker/0.1 (+personal-dashboard)",
        }

        try:
            if self._external_client is not None:
                response = await self._external_client.get(
                    SPOTIFY_CHARTS_TOP_URL, params=params, headers=headers
                )
            else:
                async with httpx.AsyncClient(timeout=15.0, follow_redirects=True) as client:
                    response = await client.get(
                        SPOTIFY_CHARTS_TOP_URL, params=params, headers=headers
                    )
        except httpx.HTTPError as exc:
            raise ChartsFetchError(
                f"Could not reach podcastcharts.byspotify.com for '{region_code.upper()}': {exc}"
            ) from exc

        if response.status_code >= 400:
            raise ChartsFetchError(
                f"Charts endpoint returned HTTP {response.status_code} for '{region_code.upper()}'."
            )

        try:
            payload = response.json()
        except ValueError as exc:
            raise ChartsFetchError(
                f"Invalid JSON returned for '{region_code.upper()}' chart."
            ) from exc

        return _parse_chart_payload(region_code, payload, limit=self.limit)

    async def fetch_uk_and_us(self) -> dict[str, list[ChartEntry]]:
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


class MockChartsClient:
    """Realistic mock UK & US Top 20 podcast charts for MOCK_DATA=true."""

    def __init__(self, limit: int = 20) -> None:
        self.limit = limit

    async def fetch_uk_and_us(self) -> dict[str, list[ChartEntry]]:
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

        def _build(region: str, items: list[tuple[str, str, str, str, str, str]]) -> list[ChartEntry]:
            entries: list[ChartEntry] = []
            for rank, (name, pub, move, show_id, c1, c2) in enumerate(items[: self.limit], start=1):
                initials = "".join(w[0] for w in name.split()[:2]).upper()
                entries.append(
                    ChartEntry(
                        region=region,
                        rank=rank,
                        show_id=show_id,
                        show_uri=f"spotify:show:{show_id}",
                        show_name=name,
                        publisher=pub,
                        description=f"Top {region.upper()} chart podcast hosted by {pub}.",
                        image_url=_svg_data_uri(initials, c1, c2),
                        external_url=f"https://open.spotify.com/show/{show_id}",
                        rank_move=move,
                        fetched_at=now_iso,
                    )
                )
            return entries

        return {
            "gb": _build("gb", uk_raw),
            "us": _build("us", us_raw),
        }

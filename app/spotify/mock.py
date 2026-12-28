"""Offline mock Spotify data client for local development (MOCK_DATA=true)."""

from __future__ import annotations

from datetime import date, timedelta

from app.models import Episode, Show


def _svg_data_uri(initials: str, bg_hex: str, accent_hex: str) -> str:
    svg = (
        f"<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 120 120'>"
        f"<defs><linearGradient id='g' x1='0' y1='0' x2='1' y2='1'>"
        f"<stop offset='0%' stop-color='{bg_hex}'/>"
        f"<stop offset='100%' stop-color='{accent_hex}'/></linearGradient></defs>"
        f"<rect width='120' height='120' rx='16' fill='url(#g)'/>"
        f"<text x='60' y='70' text-anchor='middle' font-family='system-ui,sans-serif' "
        f"font-size='40' font-weight='700' fill='white'>{initials}</text>"
        f"</svg>"
    )
    return f"data:image/svg+xml;utf8,{svg}"


class MockSpotifyClient:
    """Provides realistic followed podcasts and episodes without network access."""

    def __init__(self, episodes_per_show: int = 5) -> None:
        self.episodes_per_show = episodes_per_show

    async def fetch_library(self) -> tuple[list[Show], list[Episode]]:
        today = date.today()

        shows = [
            Show(
                id="mock_show_trip",
                name="The Rest Is Politics",
                publisher="Goalhanger",
                description="Alastair Campbell and Rory Stewart lift the lid on the secrets of Westminster and global politics.",
                image_url=_svg_data_uri("RP", "#1e3a8a", "#3b82f6"),
                external_url="https://open.spotify.com/show/1Ysx8g1Iw42gVANiUVzsZC",
                total_episodes=420,
                added_at=(today - timedelta(days=200)).isoformat(),
            ),
            Show(
                id="mock_show_trih",
                name="The Rest Is History",
                publisher="Goalhanger",
                description="Tom Holland and Dominic Sandbrook interrogate the past and attempt to de-tangle the present.",
                image_url=_svg_data_uri("RH", "#7c2d12", "#ea580c"),
                external_url="https://open.spotify.com/show/7Cvsbcjhtur7nplC148TWy",
                total_episodes=540,
                added_at=(today - timedelta(days=180)).isoformat(),
            ),
            Show(
                id="mock_show_dd",
                name="Darknet Diaries",
                publisher="Jack Rhysider",
                description="True stories from the dark side of the Internet: hackers, breaches, shadow government activity, and cybercrime.",
                image_url=_svg_data_uri("DD", "#18181b", "#dc2626"),
                external_url="https://open.spotify.com/show/4XPl3uEEL9hvqMkoZrzbx5",
                total_episodes=155,
                added_at=(today - timedelta(days=150)).isoformat(),
            ),
            Show(
                id="mock_show_acq",
                name="Acquired",
                publisher="Ben Gilbert and David Rosenthal",
                description="Every company has a story. Deep-dive playbooks behind the world's greatest businesses.",
                image_url=_svg_data_uri("AQ", "#064e3b", "#10b981"),
                external_url="https://open.spotify.com/show/7Fj0XEuUQLUqoMZQdsLXqp",
                total_episodes=170,
                added_at=(today - timedelta(days=90)).isoformat(),
            ),
            Show(
                id="mock_show_hf",
                name="Hard Fork",
                publisher="The New York Times",
                description="Kevin Roose and Casey Newton explore the rapidly changing world of tech and AI.",
                image_url=_svg_data_uri("HF", "#4c1d95", "#a855f7"),
                external_url="https://open.spotify.com/show/44fllMHilHJH2i0hrASy74",
                total_episodes=195,
                added_at=(today - timedelta(days=45)).isoformat(),
            ),
        ]

        show_map = {s.id: s for s in shows}

        raw_episodes = [
            # (id, show_id, days_ago, name, desc, dur_min, fully_played, resume_min)
            (
                "mock_ep_01",
                "mock_show_trip",
                0,
                "Emergency Budget Fallout & European Security",
                "Alastair and Rory unpack this week's fiscal announcements, parliamentary pushback, and what shifting alliances mean for UK defence.",
                52,
                False,
                0,
            ),
            (
                "mock_ep_02",
                "mock_show_hf",
                0,
                "The Agentic Coding Wave + Open Models Catch Up",
                "Kevin and Casey test the latest developer agents, debate whether coding benchmarks still matter, and look at hardware supply constraints.",
                64,
                False,
                23,
            ),
            (
                "mock_ep_03",
                "mock_show_trih",
                1,
                "The Fall of Constantinople: Part 2 — The Walls",
                "As Mehmed II brings his giant cannon up to the Theodosian Walls, Constantine XI scrambles for allies across a divided Christendom.",
                58,
                False,
                0,
            ),
            (
                "mock_ep_04",
                "mock_show_dd",
                2,
                "Ep 156: The Red Team Who Walked In",
                "A physical penetration tester recounts how a clipboard, a lanyard printer, and three minutes of small talk unlocked a tier-1 data center.",
                47,
                False,
                19,
            ),
            (
                "mock_ep_05",
                "mock_show_trip",
                3,
                "Question Time: Electoral Reform, Polling & Civil Service",
                "Listener questions on proportional representation, why opinion polls diverge, and how ministers actually make decisions under pressure.",
                44,
                True,
                0,
            ),
            (
                "mock_ep_06",
                "mock_show_acq",
                4,
                "TSMC (Revisited): The Foundry That Runs the World",
                "Ben and David trace Morris Chang's unconventional bet on pure-play semiconductor manufacturing, EUV lithography, and global supply chains.",
                215,
                False,
                84,
            ),
            (
                "mock_ep_07",
                "mock_show_trih",
                5,
                "The Fall of Constantinople: Part 1 — The City of the World's Desire",
                "Setting the stage in 1453: how the Byzantine Empire shrank to a single legendary metropolis standing at the crossroads of two continents.",
                55,
                True,
                0,
            ),
            (
                "mock_ep_08",
                "mock_show_hf",
                7,
                "Social Networks After Algorithms & Listener Mailbag",
                "Are chronological feeds making a comeback? Plus a lively mailbag covering smart glasses, local LLMs, and podcast listening habits.",
                61,
                True,
                0,
            ),
            (
                "mock_ep_09",
                "mock_show_dd",
                10,
                "Ep 155: Supply Chain Ghost",
                "How security researchers discovered a years-long backdoor hidden inside a widely deployed open-source compression utility.",
                51,
                False,
                0,
            ),
            (
                "mock_ep_10",
                "mock_show_acq",
                14,
                "IKEA: Flat-Pack Logistics & The Billy Bookcase Empire",
                "From rural Sweden to 470+ warehouse showrooms worldwide — how Ingvar Kamprad turned design constraints into an unbeatable cost moat.",
                188,
                True,
                0,
            ),
        ]

        episodes: list[Episode] = []
        counts_per_show: dict[str, int] = {}
        for ep_id, show_id, days_ago, name, desc, dur_min, played, resume_min in raw_episodes:
            if counts_per_show.get(show_id, 0) >= self.episodes_per_show:
                continue
            counts_per_show[show_id] = counts_per_show.get(show_id, 0) + 1
            show = show_map[show_id]
            episodes.append(
                Episode(
                    id=ep_id,
                    show_id=show_id,
                    name=name,
                    description=desc,
                    release_date=(today - timedelta(days=days_ago)).isoformat(),
                    release_date_precision="day",
                    duration_ms=dur_min * 60_000,
                    image_url=show.image_url,
                    external_url=show.external_url,
                    fully_played=played,
                    resume_position_ms=resume_min * 60_000,
                    show_name=show.name,
                    show_publisher=show.publisher,
                    show_image_url=show.image_url,
                )
            )

        return shows, episodes

    async def fetch_saved_episodes(self) -> list[Episode]:
        """Return sample episodes for the 'Your Episodes' tab in MOCK_DATA=true mode."""
        _, episodes = await self.fetch_library()
        saved = episodes[:3]
        for idx, ep in enumerate(saved):
            ep.saved_to_episodes = True
            ep.added_at = f"{date.today() - timedelta(days=idx)}T10:00:00Z"
        return saved

    async def save_episode_to_library(self, episode_id: str) -> None:
        """Mock no-op for adding an episode to 'Your Episodes'."""
        return None

    async def remove_episode_from_library(self, episode_id: str) -> None:
        """Mock no-op for removing an episode from 'Your Episodes'."""
        return None

    async def play_episode(
        self,
        episode_id: str,
        *,
        position_ms: int | None = None,
    ) -> str:
        """Mock Spotify Connect playback."""
        return "Mock Spotify Player"

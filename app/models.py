"""Domain models for shows, episodes, charts, and sync state."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

PlaybackStatus = Literal["unplayed", "in_progress", "played", "unknown"]


@dataclass(slots=True)
class Show:
    id: str
    name: str
    publisher: str
    description: str
    image_url: str
    external_url: str
    total_episodes: int = 0
    added_at: str = ""
    episode_count: int = 0
    unplayed_count: int = 0


@dataclass(slots=True)
class Episode:
    id: str
    show_id: str
    name: str
    description: str
    release_date: str
    release_date_precision: str
    duration_ms: int
    image_url: str
    external_url: str
    fully_played: bool = False
    resume_position_ms: int = 0
    has_resume_point: bool = True
    playback_override: str = ""  # "", "played", or "unplayed" (local override)
    saved_to_episodes: bool = False
    added_at: str = ""
    # Joined fields for display
    show_name: str = ""
    show_publisher: str = ""
    show_image_url: str = ""

    @property
    def playback_status(self) -> PlaybackStatus:
        if self.playback_override == "played":
            return "played"
        if self.playback_override == "unplayed":
            return "unplayed"
        if not self.has_resume_point:
            return "unknown"
        if self.fully_played:
            return "played"
        if self.resume_position_ms > 0:
            return "in_progress"
        return "unplayed"

    @property
    def progress_percent(self) -> int:
        if self.playback_override == "played":
            return 100
        if self.playback_override == "unplayed":
            return 0
        if self.fully_played:
            return 100
        if self.duration_ms <= 0 or self.resume_position_ms <= 0:
            return 0
        pct = round((self.resume_position_ms / self.duration_ms) * 100)
        return max(1, min(99, pct))

    @property
    def remaining_ms(self) -> int:
        if self.playback_override == "played":
            return 0
        if self.playback_override == "unplayed":
            return max(0, self.duration_ms)
        if self.fully_played:
            return 0
        return max(0, self.duration_ms - self.resume_position_ms)


@dataclass(slots=True)
class ChartEntry:
    region: str  # "gb" or "us"
    rank: int
    show_id: str
    show_uri: str
    show_name: str
    publisher: str
    description: str
    image_url: str
    external_url: str
    rank_move: str = "UNCHANGED"  # UP, DOWN, UNCHANGED, NEW
    fetched_at: str = ""
    is_followed: bool = False


@dataclass(slots=True)
class SyncState:
    last_synced_at: str | None = None
    last_sync_status: str = "never"  # never, ok, error, token_expired
    last_sync_error: str | None = None
    charts_synced_at: str | None = None
    charts_status: str = "never"
    charts_error: str | None = None
    show_count: int = 0
    episode_count: int = 0
    saved_episode_count: int = 0
    unplayed_count: int = 0


@dataclass(slots=True)
class AuthStatus:
    mode: str  # "manual" or "oauth"
    authenticated: bool
    needs_token_refresh: bool = False
    has_refresh_token: bool = False
    expires_at: float | None = None
    message: str = ""

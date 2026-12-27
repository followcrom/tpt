"""Typed application settings loaded from environment variables / .env."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Literal
from urllib.parse import urlparse

from dotenv import load_dotenv

AuthMode = Literal["manual", "oauth"]


def _parse_bool(value: str | None, default: bool = False) -> bool:
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _parse_int(value: str | None, default: int, minimum: int = 0, maximum: int | None = None) -> int:
    if value is None or not value.strip():
        return default
    parsed = int(value.strip())
    if parsed < minimum:
        parsed = minimum
    if maximum is not None and parsed > maximum:
        parsed = maximum
    return parsed


@dataclass(frozen=True, slots=True)
class Settings:
    auth_mode: AuthMode = "manual"
    mock_data: bool = False

    # Mode A: manual token
    spotify_access_token: str = ""

    # Mode B: OAuth 2.0 Authorization Code Flow
    spotify_client_id: str = ""
    spotify_client_secret: str = ""
    spotify_redirect_uri: str = "http://127.0.0.1:8000/auth/callback"
    oauth_token_file: Path = Path("data/oauth_tokens.json")

    # Storage & Sync
    database_path: Path = Path("data/podcasts.db")
    episodes_per_show: int = 5
    max_concurrency: int = 4
    sync_interval_minutes: int = 60
    spotify_market: str = ""

    # Server
    app_host: str = "127.0.0.1"
    app_port: int = 8000

    def validate(self) -> None:
        if self.auth_mode not in ("manual", "oauth"):
            raise ValueError(f"AUTH_MODE must be 'manual' or 'oauth', got {self.auth_mode!r}")

        if self.auth_mode == "oauth" and self.spotify_redirect_uri:
            parsed = urlparse(self.spotify_redirect_uri)
            if parsed.hostname == "localhost":
                raise ValueError(
                    "SPOTIFY_REDIRECT_URI must NOT use 'localhost'. "
                    "Use 'http://127.0.0.1:<PORT>/auth/callback' locally or "
                    "'https://<YOUR_DOMAIN>/auth/callback' in production."
                )

    @classmethod
    def from_env(cls, env_file: str | Path | None = ".env") -> Settings:
        if env_file is not None:
            load_dotenv(env_file, override=False)

        raw_mode = os.getenv("AUTH_MODE", "manual").strip().lower()
        if raw_mode not in ("manual", "oauth"):
            raise ValueError(f"Invalid AUTH_MODE={raw_mode!r}; expected 'manual' or 'oauth'")

        settings = cls(
            auth_mode=raw_mode,  # type: ignore[arg-type]
            mock_data=_parse_bool(os.getenv("MOCK_DATA"), default=False),
            spotify_access_token=os.getenv("SPOTIFY_ACCESS_TOKEN", "").strip(),
            spotify_client_id=os.getenv("SPOTIFY_CLIENT_ID", "").strip(),
            spotify_client_secret=os.getenv("SPOTIFY_CLIENT_SECRET", "").strip(),
            spotify_redirect_uri=os.getenv(
                "SPOTIFY_REDIRECT_URI", "http://127.0.0.1:8000/auth/callback"
            ).strip(),
            oauth_token_file=Path(os.getenv("OAUTH_TOKEN_FILE", "data/oauth_tokens.json").strip()),
            database_path=Path(os.getenv("DATABASE_PATH", "data/podcasts.db").strip()),
            episodes_per_show=_parse_int(os.getenv("EPISODES_PER_SHOW"), default=5, minimum=1, maximum=50),
            max_concurrency=_parse_int(os.getenv("MAX_CONCURRENCY"), default=4, minimum=1, maximum=10),
            sync_interval_minutes=_parse_int(os.getenv("SYNC_INTERVAL_MINUTES"), default=60, minimum=0),
            spotify_market=os.getenv("SPOTIFY_MARKET", "").strip().upper(),
            app_host=os.getenv("APP_HOST", "127.0.0.1").strip(),
            app_port=_parse_int(os.getenv("APP_PORT"), default=8000, minimum=1, maximum=65535),
        )
        settings.validate()
        return settings

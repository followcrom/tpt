"""Mode A: Manual access token provider for local dev behind corporate firewalls.

IMPORTANT: This module NEVER makes outbound requests to accounts.spotify.com.
"""

from __future__ import annotations

from app.auth.base import TokenExpiredError
from app.models import AuthStatus


def _clean_token(raw: str) -> str:
    token = raw.strip()
    if token.lower().startswith("bearer "):
        token = token[7:].strip()
    return token


class ManualAuthProvider:
    """Uses SPOTIFY_ACCESS_TOKEN from .env with in-memory runtime replacement on 401."""

    mode: str = "manual"

    def __init__(self, initial_token: str = "") -> None:
        self._access_token: str = _clean_token(initial_token)
        self._needs_token_refresh: bool = not bool(self._access_token)

    async def get_access_token(self) -> str:
        if not self._access_token or self._needs_token_refresh:
            self._needs_token_refresh = True
            raise TokenExpiredError(
                "Spotify access token is missing or expired. "
                "Paste a fresh token in the dashboard (AUTH_MODE=manual never contacts accounts.spotify.com)."
            )
        return self._access_token

    async def on_unauthorized(self) -> str | None:
        # Strict firewall rule: NEVER contact accounts.spotify.com in manual mode.
        self._needs_token_refresh = True
        raise TokenExpiredError(
            "Spotify returned 401 Unauthorized. Access tokens expire after 60 minutes — "
            "mint a fresh token off-network and paste it below without restarting the server."
        )

    def update_access_token(self, raw_token: str) -> None:
        cleaned = _clean_token(raw_token)
        if not cleaned:
            raise ValueError("Access token cannot be empty.")
        self._access_token = cleaned
        self._needs_token_refresh = False

    def get_status(self) -> AuthStatus:
        if self._access_token and not self._needs_token_refresh:
            return AuthStatus(
                mode=self.mode,
                authenticated=True,
                needs_token_refresh=False,
                message="Using manual access token (no calls to accounts.spotify.com).",
            )
        return AuthStatus(
            mode=self.mode,
            authenticated=False,
            needs_token_refresh=True,
            message="Paste a fresh Spotify access token to sync.",
        )

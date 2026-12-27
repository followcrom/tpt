"""AuthProvider protocol and auth exceptions."""

from __future__ import annotations

from typing import Protocol

from app.models import AuthStatus


class AuthError(Exception):
    """Base error for Spotify authentication issues."""


class AuthConfigurationError(AuthError):
    """Raised when auth environment variables are missing or invalid."""


class TokenExpiredError(AuthError):
    """Raised when the Spotify access token is missing, invalid, or expired."""


class AuthProvider(Protocol):
    mode: str

    async def get_access_token(self) -> str:
        """Return a valid Bearer access token or raise TokenExpiredError."""
        ...

    async def on_unauthorized(self) -> str | None:
        """Handle a 401 from api.spotify.com.

        In oauth mode, refreshes and returns a new access token.
        In manual mode, never calls accounts.spotify.com and raises TokenExpiredError.
        """
        ...

    def get_status(self) -> AuthStatus:
        """Return non-sensitive auth state for display in the dashboard."""
        ...

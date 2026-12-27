"""Authentication providers (manual dev mode and production OAuth mode)."""

from app.auth.base import (
    AuthConfigurationError,
    AuthError,
    AuthProvider,
    TokenExpiredError,
)
from app.auth.manual import ManualAuthProvider
from app.auth.oauth import OAuthAuthProvider
from app.config import Settings


def create_auth_provider(settings: Settings) -> AuthProvider:
    if settings.auth_mode == "manual":
        return ManualAuthProvider(initial_token=settings.spotify_access_token)
    if settings.auth_mode == "oauth":
        return OAuthAuthProvider(
            client_id=settings.spotify_client_id,
            client_secret=settings.spotify_client_secret,
            redirect_uri=settings.spotify_redirect_uri,
            token_file=settings.oauth_token_file,
        )
    raise AuthConfigurationError(f"Unsupported AUTH_MODE: {settings.auth_mode!r}")


__all__ = [
    "AuthConfigurationError",
    "AuthError",
    "AuthProvider",
    "ManualAuthProvider",
    "OAuthAuthProvider",
    "TokenExpiredError",
    "create_auth_provider",
]

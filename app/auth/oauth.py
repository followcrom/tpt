"""Mode B: Spotify OAuth 2.0 Authorization Code Flow with refresh token persistence."""

from __future__ import annotations

import asyncio
import json
import os
import secrets
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlencode, urlparse

import httpx

from app.auth.base import AuthConfigurationError, AuthError, TokenExpiredError
from app.models import AuthStatus

SPOTIFY_AUTHORIZE_URL = "https://accounts.spotify.com/authorize"
SPOTIFY_TOKEN_URL = "https://accounts.spotify.com/api/token"
SPOTIFY_SCOPES = (
    "user-library-read user-library-modify user-read-playback-position "
    "user-modify-playback-state user-read-playback-state"
)
TOKEN_EXPIRY_BUFFER_SECONDS = 60


class OAuthAuthProvider:
    """Handles Authorization Code Flow, secure refresh_token persistence, and auto-refresh."""

    mode: str = "oauth"

    def __init__(
        self,
        *,
        client_id: str,
        client_secret: str,
        redirect_uri: str,
        token_file: Path | str,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self.client_id = client_id.strip()
        self.client_secret = client_secret.strip()
        self.redirect_uri = redirect_uri.strip()
        self.token_file = Path(token_file)
        self._external_client = http_client

        if self.redirect_uri:
            parsed = urlparse(self.redirect_uri)
            if parsed.hostname == "localhost":
                raise AuthConfigurationError(
                    "SPOTIFY_REDIRECT_URI must not use 'localhost'. "
                    "Use 'http://127.0.0.1:<PORT>/auth/callback' or your HTTPS domain."
                )

        self._lock = asyncio.Lock()
        self._pending_states: dict[str, float] = {}
        self._access_token: str = ""
        self._refresh_token: str = ""
        self._expires_at: float = 0.0
        self._load_tokens()

    def _require_oauth_config(self) -> None:
        missing = []
        if not self.client_id:
            missing.append("SPOTIFY_CLIENT_ID")
        if not self.client_secret:
            missing.append("SPOTIFY_CLIENT_SECRET")
        if not self.redirect_uri:
            missing.append("SPOTIFY_REDIRECT_URI")
        if missing:
            raise AuthConfigurationError(
                f"Missing required OAuth environment variables: {', '.join(missing)}"
            )

    def _load_tokens(self) -> None:
        if not self.token_file.exists():
            return
        try:
            data = json.loads(self.token_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return
        self._access_token = str(data.get("access_token", "")).strip()
        self._refresh_token = str(data.get("refresh_token", "")).strip()
        try:
            self._expires_at = float(data.get("expires_at", 0.0))
        except (TypeError, ValueError):
            self._expires_at = 0.0

    def _save_tokens(self) -> None:
        self.token_file.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "access_token": self._access_token,
            "refresh_token": self._refresh_token,
            "expires_at": self._expires_at,
            "scope": SPOTIFY_SCOPES,
            "updated_at": time.time(),
        }
        tmp_path = self.token_file.with_suffix(self.token_file.suffix + ".tmp")
        fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, indent=2)
        except Exception:
            if tmp_path.exists():
                tmp_path.unlink(missing_ok=True)
            raise
        os.replace(tmp_path, self.token_file)
        try:
            os.chmod(self.token_file, 0o600)
        except OSError:
            pass

    def build_authorize_url(self) -> str:
        """Build the Spotify /authorize URL and record a one-time CSRF state token."""
        self._require_oauth_config()
        self._prune_states()
        state = secrets.token_urlsafe(24)
        self._pending_states[state] = time.time() + 600  # valid for 10 minutes
        params = {
            "client_id": self.client_id,
            "response_type": "code",
            "redirect_uri": self.redirect_uri,
            "scope": SPOTIFY_SCOPES,
            "state": state,
            "show_dialog": "false",
        }
        return f"{SPOTIFY_AUTHORIZE_URL}?{urlencode(params)}"

    def _prune_states(self) -> None:
        now = time.time()
        expired = [k for k, exp in self._pending_states.items() if exp < now]
        for key in expired:
            self._pending_states.pop(key, None)

    async def exchange_code(self, *, code: str, state: str) -> None:
        """Exchange the authorization code for access + refresh tokens and persist them."""
        self._require_oauth_config()
        self._prune_states()
        if not state or state not in self._pending_states:
            raise AuthError("Invalid or expired OAuth state parameter. Please try connecting again.")
        self._pending_states.pop(state, None)

        token_data = await self._post_token(
            {
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": self.redirect_uri,
            }
        )
        self._apply_token_response(token_data)

    async def get_access_token(self) -> str:
        now = time.time()
        if self._access_token and now < (self._expires_at - TOKEN_EXPIRY_BUFFER_SECONDS):
            return self._access_token

        async with self._lock:
            now = time.time()
            if self._access_token and now < (self._expires_at - TOKEN_EXPIRY_BUFFER_SECONDS):
                return self._access_token
            return await self._refresh_locked()

    async def on_unauthorized(self) -> str | None:
        async with self._lock:
            return await self._refresh_locked()

    async def _refresh_locked(self) -> str:
        if not self._refresh_token:
            raise TokenExpiredError(
                "Spotify account is not connected yet. Visit /auth/login to authorize."
            )
        self._require_oauth_config()
        token_data = await self._post_token(
            {
                "grant_type": "refresh_token",
                "refresh_token": self._refresh_token,
            }
        )
        self._apply_token_response(token_data)
        return self._access_token

    async def _post_token(self, form_data: dict[str, str]) -> dict[str, Any]:
        if self._external_client is not None:
            response = await self._external_client.post(
                SPOTIFY_TOKEN_URL,
                data=form_data,
                auth=(self.client_id, self.client_secret),
                headers={"Accept": "application/json"},
            )
        else:
            async with httpx.AsyncClient(timeout=20.0) as client:
                response = await client.post(
                    SPOTIFY_TOKEN_URL,
                    data=form_data,
                    auth=(self.client_id, self.client_secret),
                    headers={"Accept": "application/json"},
                )

        if response.status_code >= 400:
            detail = ""
            try:
                err_json = response.json()
                detail = err_json.get("error_description") or err_json.get("error") or ""
            except ValueError:
                detail = response.text[:200]
            if response.status_code in (400, 401):
                raise TokenExpiredError(
                    f"Spotify token request failed ({response.status_code}): {detail or 're-authorize via /auth/login'}"
                )
            raise AuthError(f"Spotify token endpoint returned {response.status_code}: {detail}")

        return response.json()

    def _apply_token_response(self, data: dict[str, Any]) -> None:
        access_token = str(data.get("access_token", "")).strip()
        if not access_token:
            raise AuthError("Spotify token response did not include an access_token.")

        expires_in = int(data.get("expires_in", 3600))
        self._access_token = access_token
        # Spotify may omit refresh_token on refresh responses; preserve the existing one.
        new_refresh = str(data.get("refresh_token", "")).strip()
        if new_refresh:
            self._refresh_token = new_refresh
        self._expires_at = time.time() + expires_in
        self._save_tokens()

    def get_status(self) -> AuthStatus:
        has_refresh = bool(self._refresh_token)
        valid_access = bool(self._access_token) and time.time() < self._expires_at
        if has_refresh:
            return AuthStatus(
                mode=self.mode,
                authenticated=True,
                needs_token_refresh=not valid_access,
                has_refresh_token=True,
                expires_at=self._expires_at,
                message="Connected via OAuth (auto-refresh enabled).",
            )
        return AuthStatus(
            mode=self.mode,
            authenticated=False,
            needs_token_refresh=True,
            has_refresh_token=False,
            message="Click 'Connect Spotify' to authorize your account.",
        )

"""Tests for ManualAuthProvider and OAuthAuthProvider."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from app.auth import (
    AuthConfigurationError,
    ManualAuthProvider,
    OAuthAuthProvider,
    TokenExpiredError,
)
from app.config import Settings


@pytest.mark.asyncio
async def test_manual_auth_never_contacts_accounts_and_updates_at_runtime() -> None:
    provider = ManualAuthProvider(initial_token="Bearer initial-secret-token")
    assert await provider.get_access_token() == "initial-secret-token"
    assert provider.get_status().authenticated is True

    # 401 in manual mode raises TokenExpiredError immediately (no network calls)
    with pytest.raises(TokenExpiredError):
        await provider.on_unauthorized()

    assert provider.get_status().needs_token_refresh is True
    assert provider.get_status().authenticated is False

    # Updating token in-memory clears expired state without restart
    provider.update_access_token("  fresh-token-123  ")
    assert await provider.get_access_token() == "fresh-token-123"
    assert provider.get_status().authenticated is True


def test_oauth_rejects_localhost_redirect_uri(tmp_path: Path) -> None:
    with pytest.raises(AuthConfigurationError, match="localhost"):
        OAuthAuthProvider(
            client_id="cid",
            client_secret="csec",
            redirect_uri="http://localhost:8000/auth/callback",
            token_file=tmp_path / "tokens.json",
        )

    settings = Settings(
        auth_mode="oauth",
        spotify_redirect_uri="http://localhost:8000/auth/callback",
    )
    with pytest.raises(ValueError, match="localhost"):
        settings.validate()


@pytest.mark.asyncio
async def test_oauth_authorize_exchange_and_auto_refresh(tmp_path: Path) -> None:
    calls: list[dict[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://accounts.spotify.com/api/token"
        body = parse_qs(request.content.decode("utf-8"))
        grant = body["grant_type"][0]
        calls.append({"grant_type": grant})

        if grant == "authorization_code":
            return httpx.Response(
                200,
                json={
                    "access_token": "access-1",
                    "refresh_token": "refresh-persisted",
                    "expires_in": 3600,
                },
            )
        if grant == "refresh_token":
            assert body["refresh_token"][0] == "refresh-persisted"
            # Spotify often omits refresh_token on refresh responses
            return httpx.Response(
                200,
                json={
                    "access_token": "access-2",
                    "expires_in": 3600,
                },
            )
        return httpx.Response(400, json={"error": "unsupported_grant_type"})

    token_file = tmp_path / "oauth_tokens.json"
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = OAuthAuthProvider(
            client_id="client-id",
            client_secret="client-secret",
            redirect_uri="http://127.0.0.1:8000/auth/callback",
            token_file=token_file,
            http_client=client,
        )

        auth_url = provider.build_authorize_url()
        parsed = urlparse(auth_url)
        query = parse_qs(parsed.query)
        assert parsed.netloc == "accounts.spotify.com"
        assert "user-library-read" in query["scope"][0]
        assert "user-library-modify" in query["scope"][0]
        assert "user-read-playback-position" in query["scope"][0]
        assert "user-modify-playback-state" in query["scope"][0]
        assert "user-read-playback-state" in query["scope"][0]
        state = query["state"][0]

        await provider.exchange_code(code="code-abc", state=state)
        assert await provider.get_access_token() == "access-1"
        assert token_file.exists()
        assert (os.stat(token_file).st_mode & 0o777) == 0o600

        saved = json.loads(token_file.read_text(encoding="utf-8"))
        assert saved["refresh_token"] == "refresh-persisted"

        # Simulate expired access token -> automatic refresh preserves refresh_token
        provider._expires_at = time.time() - 10
        refreshed = await provider.get_access_token()
        assert refreshed == "access-2"
        assert len(calls) == 2

        reloaded = json.loads(token_file.read_text(encoding="utf-8"))
        assert reloaded["access_token"] == "access-2"
        assert reloaded["refresh_token"] == "refresh-persisted"

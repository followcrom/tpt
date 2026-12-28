"""Tests for SpotifyClient (pagination, concurrency, 429 retry, 401 handling) and ChartsClient."""

from __future__ import annotations

import asyncio

import httpx
import pytest

from app.auth import ManualAuthProvider, TokenExpiredError
from app.charts import ChartsClient, ChartsFetchError
from app.spotify import SpotifyAPIError, SpotifyClient


class _RefreshingAuthStub:
    mode = "oauth"

    def __init__(self) -> None:
        self.token = "expired-token"
        self.refresh_calls = 0

    async def get_access_token(self) -> str:
        return self.token

    async def on_unauthorized(self) -> str | None:
        self.refresh_calls += 1
        self.token = "fresh-oauth-token"
        return self.token

    def get_status(self):
        raise NotImplementedError


@pytest.mark.asyncio
async def test_spotify_pagination_per_show_episodes_and_concurrency() -> None:
    requested_paths: list[str] = []
    active_episode_calls = 0
    peak_episode_calls = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal active_episode_calls, peak_episode_calls
        assert request.url.host == "api.spotify.com"
        requested_paths.append(request.url.path)

        if request.url.path == "/v1/me/shows":
            offset = int(request.url.params.get("offset", "0"))
            if offset == 0:
                return httpx.Response(
                    200,
                    json={
                        "items": [
                            {
                                "added_at": "2026-01-01T00:00:00Z",
                                "show": {
                                    "id": f"show_{i}",
                                    "name": f"Show {i}",
                                    "publisher": "Pub",
                                    "description": "Desc",
                                    "images": [{"url": "https://img/1.jpg", "width": 300}],
                                    "external_urls": {"spotify": f"https://open.spotify.com/show/show_{i}"},
                                    "total_episodes": 10,
                                },
                            }
                            for i in range(1, 5)
                        ],
                        "next": "https://api.spotify.com/v1/me/shows?offset=4&limit=50",
                    },
                )
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "added_at": "2026-01-02T00:00:00Z",
                            "show": {
                                "id": "show_5",
                                "name": "Show 5",
                                "publisher": "Pub",
                                "description": "Desc",
                                "images": [],
                                "external_urls": {"spotify": "https://open.spotify.com/show/show_5"},
                                "total_episodes": 5,
                            },
                        }
                    ],
                    "next": None,
                },
            )

        if request.url.path.startswith("/v1/shows/") and request.url.path.endswith("/episodes"):
            assert request.url.params.get("limit") == "5"
            active_episode_calls += 1
            peak_episode_calls = max(peak_episode_calls, active_episode_calls)
            await asyncio.sleep(0.02)
            active_episode_calls -= 1
            show_id = request.url.path.split("/")[3]
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "id": f"ep_{show_id}_1",
                            "name": f"Episode 1 of {show_id}",
                            "description": "Great episode",
                            "release_date": "2026-12-26",
                            "release_date_precision": "day",
                            "duration_ms": 3_900_000,
                            "images": [],
                            "external_urls": {"spotify": f"https://open.spotify.com/episode/ep_{show_id}_1"},
                            "resume_point": {"fully_played": False, "resume_position_ms": 600_000},
                        }
                    ]
                },
            )

        if request.url.path == "/v1/me/library/contains":
            uris = request.url.params.get("uris", "").split(",")
            return httpx.Response(200, json=[uri.endswith("ep_show_1_1") for uri in uris])

        return httpx.Response(404)

    auth = ManualAuthProvider(initial_token="valid-token")
    async with httpx.AsyncClient(
        base_url="https://api.spotify.com",
        transport=httpx.MockTransport(handler),
    ) as http_client:
        client = SpotifyClient(auth=auth, episodes_per_show=5, max_concurrency=2, http_client=http_client)
        shows, episodes = await client.fetch_library()

    assert len(shows) == 5
    assert len(episodes) == 5
    assert peak_episode_calls <= 2
    # Confirm we never called deprecated batch endpoint GET /v1/shows?ids=...
    assert "/v1/shows" not in requested_paths
    saved_map = {ep.id: ep.saved_to_episodes for ep in episodes}
    assert saved_map["ep_show_1_1"] is True
    assert saved_map["ep_show_2_1"] is False


@pytest.mark.asyncio
async def test_spotify_respects_429_retry_after() -> None:
    attempts = 0
    sleep_delays: list[float] = []

    async def fake_sleep(delay: float) -> None:
        sleep_delays.append(delay)

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return httpx.Response(429, headers={"Retry-After": "3"})
        return httpx.Response(200, json={"items": [], "next": None})

    auth = ManualAuthProvider(initial_token="valid-token")
    async with httpx.AsyncClient(
        base_url="https://api.spotify.com",
        transport=httpx.MockTransport(handler),
    ) as http_client:
        client = SpotifyClient(auth=auth, http_client=http_client, sleep_fn=fake_sleep)
        shows = await client.fetch_followed_shows()

    assert shows == []
    assert attempts == 2
    assert len(sleep_delays) == 1
    assert sleep_delays[0] >= 3.0


@pytest.mark.asyncio
async def test_spotify_401_triggers_manual_error_and_oauth_refresh() -> None:
    # 1. Manual mode raises TokenExpiredError immediately
    def always_401(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": {"status": 401, "message": "Expired"}})

    manual_auth = ManualAuthProvider(initial_token="stale-token")
    async with httpx.AsyncClient(
        base_url="https://api.spotify.com",
        transport=httpx.MockTransport(always_401),
    ) as http_client:
        client = SpotifyClient(auth=manual_auth, http_client=http_client)
        with pytest.raises(TokenExpiredError):
            await client.fetch_followed_shows()
    assert manual_auth.get_status().needs_token_refresh is True

    # 2. OAuth mode refreshes and retries seamlessly
    def refresh_then_ok(request: httpx.Request) -> httpx.Response:
        if request.headers.get("Authorization") == "Bearer fresh-oauth-token":
            return httpx.Response(200, json={"items": [], "next": None})
        return httpx.Response(401)

    oauth_stub = _RefreshingAuthStub()
    async with httpx.AsyncClient(
        base_url="https://api.spotify.com",
        transport=httpx.MockTransport(refresh_then_ok),
    ) as http_client:
        client = SpotifyClient(auth=oauth_stub, http_client=http_client)
        shows = await client.fetch_followed_shows()
    assert shows == []
    assert oauth_stub.refresh_calls == 1


@pytest.mark.asyncio
async def test_spotify_save_episode_to_library_and_scope_errors() -> None:
    seen_requests: list[tuple[str, str, str]] = []

    def ok_handler(request: httpx.Request) -> httpx.Response:
        seen_requests.append((request.method, request.url.path, request.url.params.get("uris", "")))
        return httpx.Response(200)  # Empty body on PUT /v1/me/library

    auth = ManualAuthProvider(initial_token="valid-token")
    async with httpx.AsyncClient(
        base_url="https://api.spotify.com",
        transport=httpx.MockTransport(ok_handler),
    ) as http_client:
        client = SpotifyClient(auth=auth, http_client=http_client)
        await client.save_episode_to_library("ep123")

    assert seen_requests == [("PUT", "/v1/me/library", "spotify:episode:ep123")]

    def forbidden_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, json={"error": {"status": 403, "message": "Insufficient client scope"}})

    async with httpx.AsyncClient(
        base_url="https://api.spotify.com",
        transport=httpx.MockTransport(forbidden_handler),
    ) as http_client:
        client = SpotifyClient(auth=auth, http_client=http_client)
        with pytest.raises(Exception, match="user-library-modify"):
            await client.save_episode_to_library("ep123")


@pytest.mark.asyncio
async def test_spotify_omitted_resume_point_marks_status_unknown() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/me/shows":
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "added_at": "2026-01-01T00:00:00Z",
                            "show": {
                                "id": "show_1",
                                "name": "Show 1",
                                "publisher": "Pub",
                                "description": "",
                                "images": [],
                                "external_urls": {},
                                "total_episodes": 1,
                            },
                        }
                    ],
                    "next": None,
                },
            )
        if request.url.path == "/v1/shows/show_1/episodes":
            # Spotify omits resume_point when token lacks user-read-playback-position
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "id": "ep_no_rp",
                            "name": "Episode Without Resume Point",
                            "description": "",
                            "release_date": "2026-12-27",
                            "release_date_precision": "day",
                            "duration_ms": 1800_000,
                            "images": [],
                            "external_urls": {},
                        }
                    ]
                },
            )
        if request.url.path == "/v1/me/library/contains":
            return httpx.Response(200, json=[True])
        return httpx.Response(404)

    auth = ManualAuthProvider(initial_token="valid-token")
    async with httpx.AsyncClient(
        base_url="https://api.spotify.com",
        transport=httpx.MockTransport(handler),
    ) as http_client:
        client = SpotifyClient(auth=auth, http_client=http_client)
        _, episodes = await client.fetch_library()

    assert len(episodes) == 1
    assert episodes[0].has_resume_point is False
    assert episodes[0].playback_status == "unknown"
    assert episodes[0].saved_to_episodes is True


@pytest.mark.asyncio
async def test_spotify_fetch_and_remove_saved_episodes() -> None:
    seen: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path))
        if request.method == "GET" and request.url.path == "/v1/me/episodes":
            offset = int(request.url.params.get("offset", "0"))
            if offset == 0:
                return httpx.Response(
                    200,
                    json={
                        "items": [
                            {
                                "added_at": "2026-12-27T10:00:00Z",
                                "episode": {
                                    "id": "saved_1",
                                    "name": "Saved Episode 1",
                                    "description": "Desc",
                                    "release_date": "2026-12-25",
                                    "release_date_precision": "day",
                                    "duration_ms": 2400_000,
                                    "images": [],
                                    "external_urls": {"spotify": "https://open.spotify.com/episode/saved_1"},
                                    "show": {"id": "s1", "name": "Show One", "publisher": "Pub", "images": []},
                                },
                            }
                        ],
                        "next": "https://api.spotify.com/v1/me/episodes?offset=1&limit=50",
                    },
                )
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "added_at": "2026-12-20T10:00:00Z",
                            "episode": {
                                "id": "saved_2",
                                "name": "Saved Episode 2",
                                "description": "Desc",
                                "release_date": "2026-12-19",
                                "release_date_precision": "day",
                                "duration_ms": 3600_000,
                                "images": [],
                                "external_urls": {"spotify": "https://open.spotify.com/episode/saved_2"},
                                "show": {"id": "s2", "name": "Show Two", "publisher": "Pub", "images": []},
                            },
                        }
                    ],
                    "next": None,
                },
            )
        if request.method == "DELETE" and request.url.path == "/v1/me/library":
            assert request.url.params.get("uris") == "spotify:episode:saved_1"
            return httpx.Response(200)
        return httpx.Response(404)

    auth = ManualAuthProvider(initial_token="valid-token")
    async with httpx.AsyncClient(
        base_url="https://api.spotify.com",
        transport=httpx.MockTransport(handler),
    ) as http_client:
        client = SpotifyClient(auth=auth, http_client=http_client)
        saved = await client.fetch_saved_episodes()
        await client.remove_episode_from_library("saved_1")

    assert [e.id for e in saved] == ["saved_1", "saved_2"]
    assert saved[0].show_name == "Show One"
    assert saved[0].saved_to_episodes is True
    assert ("DELETE", "/v1/me/library") in seen


@pytest.mark.asyncio
async def test_charts_client_parses_uk_and_us_top_20_and_handles_failure() -> None:
    def ok_handler(request: httpx.Request) -> httpx.Response:
        region = request.url.params.get("region")
        payload = [
            {
                "showUri": f"spotify:show:{region}_{i}",
                "showName": f"{region.upper()} Show {i}",
                "showPublisher": f"Publisher {i}",
                "showImageUrl": f"https://img/{i}.jpg",
                "showDescription": f"Description {i}",
                "chartRankMove": "UP" if i % 2 else "NEW",
            }
            for i in range(1, 26)  # 25 items -> should slice to top 20
        ]
        return httpx.Response(200, json=payload)

    async with httpx.AsyncClient(transport=httpx.MockTransport(ok_handler)) as http_client:
        charts = await ChartsClient(limit=20, http_client=http_client).fetch_uk_and_us()

    assert set(charts.keys()) == {"gb", "us"}
    assert len(charts["gb"]) == 20
    assert len(charts["us"]) == 20
    assert charts["gb"][0].rank == 1
    assert charts["gb"][0].show_id == "gb_1"
    assert charts["gb"][0].external_url == "https://open.spotify.com/show/gb_1"

    def fail_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("TLS reset by firewall")

    async with httpx.AsyncClient(transport=httpx.MockTransport(fail_handler)) as http_client:
        with pytest.raises(ChartsFetchError, match="podcastcharts.byspotify.com"):
            await ChartsClient(http_client=http_client).fetch_uk_and_us()


@pytest.mark.asyncio
async def test_charts_client_fetches_spotify_trending_apple_and_pocketcasts() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        host = request.url.host
        path = request.url.path
        if host == "podcastcharts.byspotify.com":
            region = request.url.params.get("region", "gb")
            kind = "trend" if "trending" in path else "top"
            return httpx.Response(
                200,
                json=[
                    {
                        "showUri": f"spotify:show:{kind}_{region}_1",
                        "showName": f"{kind.title()} {region.upper()} Show",
                        "showPublisher": "Spotify Pub",
                        "showImageUrl": "https://img/s.jpg",
                        "showDescription": "Desc",
                        "chartRankMove": "NEW",
                    }
                ],
            )
        if host == "rss.marketingtools.apple.com":
            region = "gb" if "/gb/" in path else "us"
            return httpx.Response(
                200,
                json={
                    "feed": {
                        "results": [
                            {
                                "id": f"apple_{region}_1",
                                "name": f"Apple {region.upper()} Podcast",
                                "artistName": "Apple Artist",
                                "artworkUrl100": "https://is1-ssl.mzstatic.com/100x100bb.png",
                                "genres": [{"name": "History"}, {"name": "News"}],
                                "url": f"https://podcasts.apple.com/{region}/podcast/id1",
                            }
                        ]
                    }
                },
            )
        if host == "lists.pocketcasts.com":
            kind = "Trending" if "trending" in path else "Popular"
            return httpx.Response(
                200,
                json={
                    "podcasts": [
                        {
                            "uuid": "abc-123",
                            "title": f"Pocket Casts {kind} Pod",
                            "author": "Indie Host",
                            "description": "Great independent podcast.",
                            "website": "https://example.com",
                        }
                    ]
                },
            )
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http_client:
        all_charts = await ChartsClient(limit=20, http_client=http_client).fetch_all_charts()

    assert set(all_charts.keys()) == {
        "gb",
        "us",
        "spotify_trending_gb",
        "spotify_trending_us",
        "apple_gb",
        "apple_us",
        "pocketcasts_trending",
        "pocketcasts_popular",
    }
    assert all_charts["apple_gb"][0].description == "History · News"
    assert "200x200bb.png" in all_charts["apple_gb"][0].image_url
    assert all_charts["pocketcasts_trending"][0].external_url == "https://pca.st/podcast/abc-123"
    assert "abc-123.webp" in all_charts["pocketcasts_trending"][0].image_url


@pytest.mark.asyncio
async def test_spotify_client_play_episode_and_device_fallback() -> None:
    import json

    requests_seen: list[tuple[str, str, dict[str, object] | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8")) if request.content else None
        requests_seen.append((request.method, str(request.url), body))

        if request.url.path == "/v1/me/player/play":
            if "device_id=dev-mac" in str(request.url):
                return httpx.Response(204)
            # First call without device_id simulates no active device
            return httpx.Response(404, json={"error": {"status": 404, "message": "No active device"}})

        if request.url.path == "/v1/me/player/devices":
            return httpx.Response(
                200,
                json={
                    "devices": [
                        {"id": "dev-restricted", "name": "TV", "is_restricted": True, "is_active": False},
                        {"id": "dev-mac", "name": "MacBook Pro", "is_restricted": False, "is_active": False},
                    ]
                },
            )
        return httpx.Response(404)

    auth = ManualAuthProvider(initial_token="valid-token")
    async with httpx.AsyncClient(
        base_url="https://api.spotify.com",
        transport=httpx.MockTransport(handler),
    ) as http_client:
        client = SpotifyClient(auth=auth, http_client=http_client)
        device_name = await client.play_episode("ep123", position_ms=42_000)

    assert device_name == "MacBook Pro"
    assert len(requests_seen) == 3
    assert requests_seen[0][0] == "PUT"
    assert requests_seen[0][2] == {"uris": ["spotify:episode:ep123"], "position_ms": 42_000}
    assert requests_seen[1][0] == "GET"
    assert "/v1/me/player/devices" in requests_seen[1][1]
    assert requests_seen[2][0] == "PUT"
    assert "device_id=dev-mac" in requests_seen[2][1]
    assert requests_seen[2][2] == {"uris": ["spotify:episode:ep123"], "position_ms": 42_000}


@pytest.mark.asyncio
async def test_spotify_client_play_episode_no_devices_and_premium_errors() -> None:
    def no_devices_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/me/player/play":
            return httpx.Response(404, json={"error": {"status": 404, "message": "No active device"}})
        if request.url.path == "/v1/me/player/devices":
            return httpx.Response(200, json={"devices": []})
        return httpx.Response(404)

    auth = ManualAuthProvider(initial_token="valid-token")
    async with httpx.AsyncClient(
        base_url="https://api.spotify.com",
        transport=httpx.MockTransport(no_devices_handler),
    ) as http_client:
        client = SpotifyClient(auth=auth, http_client=http_client)
        with pytest.raises(SpotifyAPIError, match="No active Spotify device found"):
            await client.play_episode("ep123")

    def premium_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            403,
            json={"error": {"status": 403, "message": "Player command failed: Premium required"}},
        )

    async with httpx.AsyncClient(
        base_url="https://api.spotify.com",
        transport=httpx.MockTransport(premium_handler),
    ) as http_client:
        client = SpotifyClient(auth=auth, http_client=http_client)
        with pytest.raises(SpotifyAPIError, match="Spotify Premium is required"):
            await client.play_episode("ep123")


@pytest.mark.asyncio
@pytest.mark.parametrize("via_device_fallback", [False, True])
@pytest.mark.parametrize(
    ("reason", "expected", "blames_scope"),
    [
        ("Player command failed: Restriction violated", "Spotify said: Player command failed: Restriction violated", False),
        ("", "may be for subscribers only", False),
        ("Insufficient client scope", "user-modify-playback-state", True),
    ],
)
async def test_spotify_client_play_episode_forbidden_reasons(
    caplog: pytest.LogCaptureFixture,
    reason: str,
    expected: str,
    blames_scope: bool,
    via_device_fallback: bool,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/me/player/devices":
            return httpx.Response(200, json={"devices": [{"id": "dev1", "name": "Phone"}]})
        if via_device_fallback and "device_id" not in request.url.params:
            return httpx.Response(404, json={"error": {"status": 404, "message": "No active device"}})
        if not reason:
            return httpx.Response(403)
        return httpx.Response(403, json={"error": {"status": 403, "message": reason}})

    auth = ManualAuthProvider(initial_token="valid-token")
    async with httpx.AsyncClient(
        base_url="https://api.spotify.com",
        transport=httpx.MockTransport(handler),
    ) as http_client:
        client = SpotifyClient(auth=auth, http_client=http_client)
        with pytest.raises(SpotifyAPIError) as excinfo:
            await client.play_episode("ep123")

    assert excinfo.value.status_code == 403
    assert expected in str(excinfo.value)
    assert ("scope" in str(excinfo.value)) is blames_scope
    assert "ep123" in caplog.text
    assert (reason or "no reason given") in caplog.text

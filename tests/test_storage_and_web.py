"""End-to-end tests for SQLite storage, template filters, and HTMX/HTTP routes."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from app.auth import ManualAuthProvider, TokenExpiredError
from app.charts import MockChartsClient
from app.config import Settings
from app.main import create_app
from app.models import Episode, Show
from app.storage.db import PodcastStore
from app.web.filters import first_line, format_duration, format_release_date


def test_format_duration_and_release_date_filters() -> None:
    assert format_duration(0) == "0m"
    assert format_duration(52 * 60_000) == "52m"
    assert format_duration(60 * 60_000) == "1h 0m"
    assert format_duration(135 * 60_000) == "2h 15m"

    today = date.today()
    assert "(Today)" in format_release_date(today.isoformat())
    assert "(Yesterday)" in format_release_date((today - timedelta(days=1)).isoformat())
    assert "(3 days ago)" in format_release_date((today - timedelta(days=3)).isoformat())
    assert "(2 weeks ago)" in format_release_date((today - timedelta(days=14)).isoformat())

    assert first_line("\n  First line here.  \nSecond line ignored.") == "First line here."
    assert first_line("") == ""


def test_store_filtering_sorting_and_charts_followed_match(tmp_path: Path) -> None:
    store = PodcastStore(tmp_path / "test.db")
    store.init_db()

    shows = [
        Show("s1", "Alpha Pod", "Pub A", "Desc A", "", "https://open.spotify.com/show/s1", 2),
        Show("s2", "Beta Pod", "Pub B", "Desc B", "", "https://open.spotify.com/show/s2", 1),
    ]
    episodes = [
        Episode("e1", "s1", "Older Security Deep Dive", "Firewall architecture", "2026-12-20", "day", 3600_000, "", "", False, 0),
        Episode("e2", "s2", "Newest Played Episode", "Already finished", "2026-12-27", "day", 1800_000, "", "", True, 0),
        Episode("e3", "s1", "Mid In-Progress Ep", "Halfway through", "2026-12-25", "day", 3600_000, "", "", False, 1200_000),
    ]
    store.replace_library(shows, episodes)

    # Sorted newest-first by release date (default)
    all_eps = store.query_episodes()
    assert [e.id for e in all_eps] == ["e2", "e3", "e1"]

    # Sorted alphabetically by podcast title, then newest release date within each show
    by_podcast = store.query_episodes(sort_by="podcast")
    assert [e.id for e in by_podcast] == ["e3", "e1", "e2"]

    # Sorted by added to list (saved episodes first by added_at DESC)
    store.replace_saved_episodes(
        [
            Episode(
                "e1",
                "s1",
                "Older Security Deep Dive",
                "Firewall architecture",
                "2026-12-20",
                "day",
                3600_000,
                "",
                "",
                False,
                0,
                added_at="2026-12-28T10:00:00Z",
                show_name="Alpha Pod",
            )
        ]
    )
    by_added = store.query_episodes(sort_by="added")
    assert by_added[0].id == "e1"

    # Unplayed only (includes unplayed + in_progress, excludes fully_played)
    unplayed = store.query_episodes(unplayed_only=True)
    assert [e.id for e in unplayed] == ["e3", "e1"]
    assert unplayed[0].playback_status == "in_progress"
    assert unplayed[1].playback_status == "unplayed"

    # Filter by show
    s2_eps = store.query_episodes(show_id="s2")
    assert [e.id for e in s2_eps] == ["e2"]

    # Search by description
    matched = store.query_episodes(search="firewall")
    assert [e.id for e in matched] == ["e1"]


def test_dashboard_mock_mode_feed_filters_and_side_by_side_charts(tmp_path: Path) -> None:
    settings = Settings(
        auth_mode="manual",
        mock_data=True,
        database_path=tmp_path / "mock.db",
        sync_interval_minutes=0,
    )
    app = create_app(settings=settings, enable_background_sync=False)

    with TestClient(app) as client:
        resp = client.get("/")
        assert resp.status_code == 200
        assert "Top Podcast Tracker" in resp.text
        assert 'class="hero-banner"' in resp.text
        assert 'class="sticky-nav"' in resp.text
        assert 'id="hero-stats"' in resp.text
        assert "5 followed shows" in resp.text
        assert "AUTH_MODE: manual" in resp.text
        assert "MOCK DATA" in resp.text
        assert "The Rest Is Politics" in resp.text
        assert "United Kingdom — Top 20" in resp.text
        assert "United States — Top 20" in resp.text
        assert "Open in Spotify" in resp.text
        assert "Add to Your Episodes" in resp.text
        assert "(3 days ago)" in resp.text

        # Compact Inbox (Option A) layout without description or old filter bar
        assert 'id="feed-filters"' not in resp.text
        assert "Unplayed only" not in resp.text
        assert "Alastair and Rory unpack" not in resp.text
        assert "episode-inbox" in resp.text
        assert "episode-row--played" in resp.text
        assert "episode-row--in-progress" in resp.text
        assert "episode-row--unplayed" in resp.text
        assert "episode-check--played" in resp.text
        assert "episode-check--in-progress" in resp.text
        assert "episode-inline-progress__fill" in resp.text
        assert 'aria-label="Mark as played"' in resp.text
        assert 'aria-label="Mark as unplayed"' in resp.text
        assert "Sort by:" in resp.text
        assert "Release date" in resp.text
        assert "Added to list" in resp.text
        assert "Podcast" in resp.text

        # Sort by Podcast alphabetically puts Acquired ahead of The Rest Is Politics
        sorted_pod = client.get("/partials/feed", params={"sort": "podcast"})
        assert sorted_pod.status_code == 200
        assert sorted_pod.text.index("Acquired") < sorted_pod.text.index("The Rest Is Politics")

        # Sort by Added to list works
        sorted_added = client.get("/partials/feed", params={"sort": "added"})
        assert sorted_added.status_code == 200

        # Add an episode to Your Episodes -> bookmark flips to saved/remove state
        save_resp = client.post("/episodes/mock_ep_04/save")
        assert save_resp.status_code == 200
        assert "episode-icon-btn--saved" in save_resp.text
        assert "Remove from Your Episodes" in save_resp.text
        assert "/episodes/mock_ep_04/remove?source=feed" in save_resp.text
        assert 'id="your-episodes-container"' in save_resp.text

        your_eps_tab = client.get("/?tab=your-episodes")
        assert your_eps_tab.status_code == 200
        assert "Your Episodes" in your_eps_tab.text
        assert "The Red Team Who Walked In" in your_eps_tab.text
        assert "Played/Unplayed status unavailable" not in your_eps_tab.text

        # Sort controls on Your Episodes tab work
        your_sorted_pod = client.get("/partials/your-episodes", params={"sort": "podcast"})
        assert your_sorted_pod.status_code == 200
        assert your_sorted_pod.text.index("Darknet Diaries") < your_sorted_pod.text.index("The Rest Is Politics")

        your_sorted_rel = client.get("/partials/your-episodes", params={"sort": "release_date"})
        assert your_sorted_rel.status_code == 200

        # Clicking the saved bookmark on the feed flips it back to unsaved
        feed_remove_resp = client.post("/episodes/mock_ep_04/remove", params={"source": "feed"})
        assert feed_remove_resp.status_code == 200
        assert "Add to Your Episodes" in feed_remove_resp.text
        assert "The Red Team Who Walked In" not in feed_remove_resp.text

        # Re-add and test removal from the Your Episodes tab as well
        client.post("/episodes/mock_ep_04/save")
        remove_resp = client.post("/episodes/mock_ep_04/remove")
        assert remove_resp.status_code == 200
        assert "The Red Team Who Walked In" not in remove_resp.text.split('id="feed-container"')[0]

        # Toggle played/unplayed from Latest Episodes -> updates both tabs & survives re-sync
        mark_played = client.post(
            "/episodes/mock_ep_01/played",
            params={"source": "feed"},
            data={"status": "played"},
        )
        assert mark_played.status_code == 200
        assert 'id="your-episodes-container"' in mark_played.text
        # Verify override survives a full Sync Now
        resync = client.post("/sync")
        assert resync.status_code == 200
        feed_after = client.get("/partials/feed")
        assert feed_after.status_code == 200
        cards_after = [c.split("</article>")[0] for c in feed_after.text.split("<article ")[1:]]
        ep01_card = next(c for c in cards_after if "/episodes/mock_ep_01/played" in c)
        assert "episode-row--played" in ep01_card
        assert "episode-check--played" in ep01_card

        # Toggle back to unplayed from Your Episodes tab
        mark_unplayed = client.post(
            "/episodes/mock_ep_01/played",
            params={"source": "your_episodes"},
            data={"status": "unplayed"},
        )
        assert mark_unplayed.status_code == 200
        assert 'id="feed-container"' in mark_unplayed.text
        feed_reverted = client.get("/partials/feed")
        cards_reverted = [c.split("</article>")[0] for c in feed_reverted.text.split("<article ")[1:]]
        ep01_card_reverted = next(c for c in cards_reverted if "/episodes/mock_ep_01/played" in c)
        assert "episode-row--unplayed" in ep01_card_reverted
        assert "episode-check--unplayed" in ep01_card_reverted

        # Spotify Connect Play button is rendered and triggers playback (resuming in-progress episodes)
        assert 'hx-post="/episodes/mock_ep_02/play?context=feed"' in feed_reverted.text
        play_resp = client.post("/episodes/mock_ep_02/play", params={"context": "feed"})
        assert play_resp.status_code == 200
        assert "episode-icon-btn--playing" in play_resp.text
        assert "Playing" in play_resp.text
        assert "Mock Spotify Player" in play_resp.text
        assert "(resumed)" in play_resp.text

        # Multi-source Charts switcher works for Spotify Trending, Apple Podcasts, and Pocket Casts
        apple_charts = client.get("/partials/charts", params={"source": "apple"})
        assert apple_charts.status_code == 200
        assert "Apple Podcasts Top 20" in apple_charts.text
        assert "In Our Time" in apple_charts.text
        assert "open.spotify.com/search/" in apple_charts.text

        pc_charts = client.get("/partials/charts", params={"source": "pocketcasts"})
        assert pc_charts.status_code == 200
        assert "Trending Now" in pc_charts.text
        assert "Most Popular" in pc_charts.text
        assert "Machine Gods" in pc_charts.text

        trend_charts = client.get("/partials/charts", params={"source": "spotify_trending"})
        assert trend_charts.status_code == 200
        assert "United Kingdom — Trending" in trend_charts.text
        assert "Always On with Marina Hyde" in trend_charts.text

        # Static plain CSS stylesheet is served
        css_resp = client.get("/static/styles.css")
        assert css_resp.status_code == 200
        assert ".episode-inbox" in css_resp.text
        assert ".episode-row--played" in css_resp.text

        # Health endpoint
        health = client.get("/health")
        assert health.status_code == 200
        payload = health.json()
        assert payload["status"] == "ok"
        assert payload["shows"] == 5
        assert payload["episodes"] == 10
        assert payload["saved_episodes"] == 3


def test_manual_mode_401_token_prompt_and_live_recovery(tmp_path: Path) -> None:
    auth = ManualAuthProvider(initial_token="expired-token")

    class FlakySpotify:
        async def fetch_library(self) -> tuple[list[Show], list[Episode]]:
            token = await auth.get_access_token()
            if token != "brand-new-token":
                await auth.on_unauthorized()
            show = Show("s1", "Recovered Show", "Pub", "Desc", "", "https://open.spotify.com/show/s1", 1)
            ep = Episode(
                "ep1",
                "s1",
                "Recovered Episode",
                "Freshly synced after token paste",
                "2026-12-27",
                "day",
                45 * 60_000,
                "",
                "https://open.spotify.com/episode/ep1",
                False,
                0,
                show_name="Recovered Show",
            )
            return [show], [ep]

    settings = Settings(
        auth_mode="manual",
        mock_data=False,
        spotify_access_token="expired-token",
        database_path=tmp_path / "manual.db",
        sync_interval_minutes=0,
    )
    app = create_app(
        settings=settings,
        auth_provider=auth,
        spotify_client=FlakySpotify(),
        charts_client=MockChartsClient(limit=20),
        enable_background_sync=False,
    )

    with TestClient(app) as client:
        # 1. /auth/login is blocked in manual mode (never hits accounts.spotify.com)
        login_resp = client.get("/auth/login", follow_redirects=False)
        assert login_resp.status_code == 302
        assert login_resp.headers["location"].startswith("/?error=")

        # 2. Sync hits 401 -> renders the paste-token UI prompt
        sync_resp = client.post("/sync")
        assert sync_resp.status_code == 200
        assert "Spotify Access Token Required" in sync_resp.text
        assert 'action="/auth/manual-token"' in sync_resp.text or 'hx-post="/auth/manual-token"' in sync_resp.text

        # 3. User pastes fresh token in UI -> updates token & syncs immediately without restart
        recover_resp = client.post("/auth/manual-token", data={"access_token": "brand-new-token"})
        assert recover_resp.status_code == 200
        assert "Token updated!" in recover_resp.text
        assert "Recovered Episode" in recover_resp.text
        assert "Spotify Access Token Required" not in recover_resp.text


def test_oauth_login_and_callback_routes_bootstrap_tokens(tmp_path: Path) -> None:
    from urllib.parse import parse_qs, urlparse

    import httpx

    from app.auth import OAuthAuthProvider
    from app.spotify import MockSpotifyClient

    def token_handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://accounts.spotify.com/api/token"
        return httpx.Response(
            200,
            json={
                "access_token": "oauth-access-token",
                "refresh_token": "oauth-refresh-token",
                "expires_in": 3600,
            },
        )

    token_file = tmp_path / "oauth_tokens.json"
    settings = Settings(
        auth_mode="oauth",
        mock_data=False,
        spotify_client_id="cid",
        spotify_client_secret="csec",
        spotify_redirect_uri="http://127.0.0.1:8000/auth/callback",
        oauth_token_file=token_file,
        database_path=tmp_path / "oauth.db",
        sync_interval_minutes=0,
    )

    mock_http = httpx.AsyncClient(transport=httpx.MockTransport(token_handler))
    oauth_provider = OAuthAuthProvider(
        client_id="cid",
        client_secret="csec",
        redirect_uri="http://127.0.0.1:8000/auth/callback",
        token_file=token_file,
        http_client=mock_http,
    )
    app = create_app(
        settings=settings,
        auth_provider=oauth_provider,
        spotify_client=MockSpotifyClient(episodes_per_show=5),
        charts_client=MockChartsClient(limit=20),
        enable_background_sync=False,
    )

    with TestClient(app) as client:
        login_resp = client.get("/auth/login", follow_redirects=False)
        assert login_resp.status_code == 302
        parsed = urlparse(login_resp.headers["location"])
        params = parse_qs(parsed.query)
        assert parsed.netloc == "accounts.spotify.com"
        assert params["redirect_uri"][0] == "http://127.0.0.1:8000/auth/callback"
        assert "user-library-read" in params["scope"][0]
        assert "user-read-playback-position" in params["scope"][0]

        callback_resp = client.get(
            "/auth/callback",
            params={"code": "auth-code-123", "state": params["state"][0]},
            follow_redirects=False,
        )
        assert callback_resp.status_code == 302
        assert "notice=" in callback_resp.headers["location"]
        assert token_file.exists()

        # Library was synced as part of callback bootstrap
        health = client.get("/health").json()
        assert health["shows"] == 5
        assert health["episodes"] == 10


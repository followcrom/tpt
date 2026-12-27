"""Application entry point and ASGI factory for Top Podcast Tracker."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import uvicorn
from starlette.applications import Starlette

from app.auth import AuthProvider, create_auth_provider
from app.charts import ChartsClient, MockChartsClient
from app.config import Settings
from app.services.sync import ChartsFetcher, LibraryFetcher, SyncService
from app.spotify import MockSpotifyClient, SpotifyClient
from app.storage.db import PodcastStore
from app.web.routes import build_routes, create_templates

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)
logger = logging.getLogger(__name__)


def create_app(
    settings: Settings | None = None,
    *,
    auth_provider: AuthProvider | None = None,
    spotify_client: LibraryFetcher | None = None,
    charts_client: ChartsFetcher | None = None,
    enable_background_sync: bool = True,
) -> Starlette:
    resolved_settings = settings or Settings.from_env()
    store = PodcastStore(resolved_settings.database_path)
    resolved_auth = auth_provider or create_auth_provider(resolved_settings)

    if spotify_client is not None:
        resolved_spotify: LibraryFetcher = spotify_client
    elif resolved_settings.mock_data:
        resolved_spotify = MockSpotifyClient(episodes_per_show=resolved_settings.episodes_per_show)
    else:
        resolved_spotify = SpotifyClient(
            auth=resolved_auth,
            episodes_per_show=resolved_settings.episodes_per_show,
            max_concurrency=resolved_settings.max_concurrency,
            market=resolved_settings.spotify_market,
        )

    if charts_client is not None:
        resolved_charts: ChartsFetcher = charts_client
    elif resolved_settings.mock_data:
        resolved_charts = MockChartsClient(limit=20)
    else:
        resolved_charts = ChartsClient(limit=20)

    sync_service = SyncService(
        store=store,
        spotify_client=resolved_spotify,
        charts_client=resolved_charts,
    )

    @asynccontextmanager
    async def lifespan(app: Starlette) -> AsyncIterator[None]:
        store.init_db()
        if resolved_settings.mock_data and store.get_sync_state().show_count == 0:
            logger.info("MOCK_DATA=true with empty cache; populating initial mock dataset.")
            await sync_service.sync_all(include_charts=True)

        bg_task: asyncio.Task[None] | None = None
        if enable_background_sync and resolved_settings.sync_interval_minutes > 0:
            bg_task = asyncio.create_task(
                sync_service.run_periodic_sync(resolved_settings.sync_interval_minutes)
            )
        try:
            yield
        finally:
            if bg_task is not None:
                bg_task.cancel()
                try:
                    await bg_task
                except asyncio.CancelledError:
                    pass

    app = Starlette(routes=build_routes(), lifespan=lifespan)
    app.state.settings = resolved_settings
    app.state.store = store
    app.state.auth_provider = resolved_auth
    app.state.spotify_client = resolved_spotify
    app.state.sync_service = sync_service
    app.state.templates = create_templates()
    return app


app = create_app()


if __name__ == "__main__":
    cfg = Settings.from_env()
    uvicorn.run("app.main:app", host=cfg.app_host, port=cfg.app_port, reload=False)

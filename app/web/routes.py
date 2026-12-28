"""Starlette HTTP + HTMX routes for the podcast dashboard, sync, and auth flows."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from urllib.parse import quote

from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.routing import BaseRoute, Mount, Route
from starlette.staticfiles import StaticFiles
from starlette.templating import Jinja2Templates

from app.auth.base import AuthConfigurationError, AuthError, TokenExpiredError
from app.auth.manual import ManualAuthProvider
from app.auth.oauth import OAuthAuthProvider
from app.charts import CHART_SOURCES, CHART_SOURCES_BY_ID
from app.spotify.client import SpotifyAPIError
from app.web.filters import (
    artwork_gradient,
    first_line,
    format_duration,
    format_release_date,
    format_timestamp,
    show_initials,
    truncate_snippet,
)

TEMPLATES_DIR = Path(__file__).resolve().parent.parent.parent / "templates"
STATIC_DIR = Path(__file__).resolve().parent.parent.parent / "static"
VALID_FEED_SORTS = ("release_date", "added", "podcast")


def _normalize_sort(raw: str | None, *, default: str = "release_date") -> str:
    value = (raw or default).strip().lower()
    return value if value in VALID_FEED_SORTS else default


def _normalize_chart_source(raw: str | None) -> str:
    value = (raw or "spotify_top").strip().lower()
    return value if value in CHART_SOURCES_BY_ID else "spotify_top"


def _charts_context(store: Any, source_id: str) -> dict[str, Any]:
    spec = CHART_SOURCES_BY_ID[source_id]
    return {
        "chart_sources": CHART_SOURCES,
        "active_chart_source": source_id,
        "chart_spec": spec,
        "left_charts": store.get_charts(spec["left_key"]),
        "right_charts": store.get_charts(spec["right_key"]),
    }


def create_templates() -> Jinja2Templates:
    templates = Jinja2Templates(directory=str(TEMPLATES_DIR))
    templates.env.filters["duration"] = format_duration
    templates.env.filters["release_date"] = format_release_date
    templates.env.filters["timestamp"] = format_timestamp
    templates.env.filters["snippet"] = truncate_snippet
    templates.env.filters["first_line"] = first_line
    templates.env.filters["artwork_gradient"] = artwork_gradient
    templates.env.filters["initials"] = show_initials
    return templates


def _parse_bool_param(value: str | None) -> bool:
    if not value:
        return False
    return value.strip().lower() in {"1", "true", "on", "yes"}


def _base_context(request: Request) -> dict[str, Any]:
    app_state = request.app.state
    settings = app_state.settings
    store = app_state.store
    auth_provider = app_state.auth_provider
    sync_service = app_state.sync_service

    sync_state = store.get_sync_state()
    auth_status = auth_provider.get_status()
    show_token_prompt = (
        not settings.mock_data
        and settings.auth_mode == "manual"
        and (auth_status.needs_token_refresh or sync_state.last_sync_status == "token_expired")
    )

    return {
        "settings": settings,
        "sync_state": sync_state,
        "auth_status": auth_status,
        "is_syncing": sync_service.is_syncing,
        "show_token_prompt": show_token_prompt,
        "flash_message": request.query_params.get("notice", ""),
        "flash_error": request.query_params.get("error", ""),
    }


async def index(request: Request) -> Response:
    templates: Jinja2Templates = request.app.state.templates
    store = request.app.state.store

    active_tab = request.query_params.get("tab", "feed").strip().lower()
    if active_tab not in ("feed", "your-episodes", "charts"):
        active_tab = "feed"
    current_sort = _normalize_sort(request.query_params.get("sort"), default="release_date")
    your_sort = _normalize_sort(request.query_params.get("your_sort"), default="added")
    chart_source = _normalize_chart_source(request.query_params.get("chart_source"))

    ctx = _base_context(request)
    ctx.update(
        {
            "active_tab": active_tab,
            "current_sort": current_sort,
            "your_sort": your_sort,
            "shows": store.list_shows(),
            "episodes": store.query_episodes(sort_by=current_sort),
            "saved_episodes": store.list_saved_episodes(sort_by=your_sort),
        }
    )
    ctx.update(_charts_context(store, chart_source))
    return templates.TemplateResponse(request, "index.html", context=ctx)


async def partial_feed(request: Request) -> Response:
    templates: Jinja2Templates = request.app.state.templates
    store = request.app.state.store
    current_sort = _normalize_sort(request.query_params.get("sort"), default="release_date")

    ctx = _base_context(request)
    ctx.update(
        {
            "current_sort": current_sort,
            "episodes": store.query_episodes(sort_by=current_sort),
        }
    )
    return templates.TemplateResponse(request, "partials/feed.html", context=ctx)


async def partial_your_episodes(request: Request) -> Response:
    templates: Jinja2Templates = request.app.state.templates
    store = request.app.state.store
    your_sort = _normalize_sort(
        request.query_params.get("sort") or request.query_params.get("your_sort"),
        default="added",
    )

    ctx = _base_context(request)
    ctx.update(
        {
            "your_sort": your_sort,
            "saved_episodes": store.list_saved_episodes(sort_by=your_sort),
        }
    )
    return templates.TemplateResponse(request, "partials/your_episodes.html", context=ctx)


async def partial_charts(request: Request) -> Response:
    templates: Jinja2Templates = request.app.state.templates
    store = request.app.state.store
    chart_source = _normalize_chart_source(
        request.query_params.get("source") or request.query_params.get("chart_source")
    )

    ctx = _base_context(request)
    ctx.update(_charts_context(store, chart_source))
    return templates.TemplateResponse(request, "partials/charts.html", context=ctx)


async def trigger_sync(request: Request) -> Response:
    templates: Jinja2Templates = request.app.state.templates
    store = request.app.state.store
    sync_service = request.app.state.sync_service

    form = await request.form()
    current_sort = _normalize_sort(
        str(form.get("sort") or request.query_params.get("sort") or ""),
        default="release_date",
    )
    your_sort = _normalize_sort(
        str(form.get("your_sort") or request.query_params.get("your_sort") or ""),
        default="added",
    )
    chart_source = _normalize_chart_source(
        str(form.get("chart_source") or request.query_params.get("chart_source") or "")
    )

    result = await sync_service.sync_all(include_charts=True)

    ctx = _base_context(request)
    ctx.update(
        {
            "current_sort": current_sort,
            "your_sort": your_sort,
            "sync_result": result,
            "shows": store.list_shows(),
            "episodes": store.query_episodes(sort_by=current_sort),
            "saved_episodes": store.list_saved_episodes(sort_by=your_sort),
        }
    )
    ctx.update(_charts_context(store, chart_source))
    return templates.TemplateResponse(request, "partials/sync_response.html", context=ctx)


async def save_episode(request: Request) -> Response:
    templates: Jinja2Templates = request.app.state.templates
    store = request.app.state.store
    spotify_client = request.app.state.spotify_client
    episode_id = request.path_params["episode_id"]

    form = await request.form()
    your_sort = _normalize_sort(
        str(form.get("your_sort") or request.query_params.get("your_sort") or ""),
        default="added",
    )

    ctx = _base_context(request)
    ctx["episode_id"] = episode_id
    ctx["saved"] = False
    ctx["save_error"] = ""
    ctx["show_token_prompt_oob"] = False
    ctx["refresh_your_episodes_oob"] = False

    try:
        await spotify_client.save_episode_to_library(episode_id)
    except TokenExpiredError as exc:
        store.set_sync_meta(
            {
                "last_sync_status": "token_expired",
                "last_sync_error": str(exc),
            }
        )
        ctx = _base_context(request)
        ctx["episode_id"] = episode_id
        ctx["saved"] = False
        ctx["save_error"] = "Token expired — paste a fresh token above."
        ctx["show_token_prompt_oob"] = True
        ctx["refresh_your_episodes_oob"] = False
        return templates.TemplateResponse(request, "partials/save_episode_button.html", context=ctx)
    except (SpotifyAPIError, AuthError) as exc:
        ctx["save_error"] = str(exc)
        return templates.TemplateResponse(request, "partials/save_episode_button.html", context=ctx)

    store.mark_episode_saved(episode_id)
    ctx = _base_context(request)
    ctx["episode_id"] = episode_id
    ctx["saved"] = True
    ctx["save_error"] = ""
    ctx["show_token_prompt_oob"] = False
    ctx["refresh_your_episodes_oob"] = True
    ctx["your_sort"] = your_sort
    ctx["saved_episodes"] = store.list_saved_episodes(sort_by=your_sort)
    return templates.TemplateResponse(request, "partials/save_episode_button.html", context=ctx)


async def remove_episode(request: Request) -> Response:
    templates: Jinja2Templates = request.app.state.templates
    store = request.app.state.store
    spotify_client = request.app.state.spotify_client
    episode_id = request.path_params["episode_id"]
    source = request.query_params.get("source", "").strip().lower()

    form = await request.form()
    current_sort = _normalize_sort(
        str(form.get("sort") or request.query_params.get("sort") or ""),
        default="release_date",
    )
    your_sort = _normalize_sort(
        str(form.get("your_sort") or request.query_params.get("your_sort") or ""),
        default="added",
    )

    remove_error = ""
    show_token_prompt_oob = False

    try:
        await spotify_client.remove_episode_from_library(episode_id)
    except TokenExpiredError as exc:
        store.set_sync_meta(
            {
                "last_sync_status": "token_expired",
                "last_sync_error": str(exc),
            }
        )
        remove_error = "Token expired — paste a fresh token above."
        show_token_prompt_oob = True
    except (SpotifyAPIError, AuthError) as exc:
        remove_error = str(exc)
    else:
        store.remove_saved_episode(episode_id)

    ctx = _base_context(request)
    if source == "feed":
        ctx.update(
            {
                "episode_id": episode_id,
                "saved": bool(remove_error),
                "save_error": remove_error,
                "show_token_prompt_oob": show_token_prompt_oob,
                "refresh_your_episodes_oob": not remove_error,
                "your_sort": your_sort,
                "saved_episodes": store.list_saved_episodes(sort_by=your_sort),
            }
        )
        return templates.TemplateResponse(request, "partials/save_episode_button.html", context=ctx)

    ctx.update(
        {
            "current_sort": current_sort,
            "your_sort": your_sort,
            "saved_episodes": store.list_saved_episodes(sort_by=your_sort),
            "episodes": store.query_episodes(sort_by=current_sort),
            "remove_error": remove_error,
            "show_token_prompt_oob": show_token_prompt_oob,
            "sync_feed_oob": not remove_error,
        }
    )
    return templates.TemplateResponse(request, "partials/your_episodes.html", context=ctx)


async def toggle_episode_played(request: Request) -> Response:
    templates: Jinja2Templates = request.app.state.templates
    store = request.app.state.store
    episode_id = request.path_params["episode_id"]

    form = await request.form()
    status = str(form.get("status") or request.query_params.get("status") or "played").strip().lower()
    if status not in ("played", "unplayed"):
        return HTMLResponse("Status must be 'played' or 'unplayed'.", status_code=400)

    source = str(form.get("source") or request.query_params.get("source") or "feed").strip().lower()
    current_sort = _normalize_sort(
        str(form.get("sort") or request.query_params.get("sort") or ""),
        default="release_date",
    )
    your_sort = _normalize_sort(
        str(form.get("your_sort") or request.query_params.get("your_sort") or ""),
        default="added",
    )

    store.set_episode_playback_override(episode_id, status)

    ctx = _base_context(request)
    ctx.update(
        {
            "current_sort": current_sort,
            "your_sort": your_sort,
            "episodes": store.query_episodes(sort_by=current_sort),
            "saved_episodes": store.list_saved_episodes(sort_by=your_sort),
        }
    )

    if source == "your_episodes":
        ctx["sync_feed_oob"] = True
        return templates.TemplateResponse(request, "partials/your_episodes.html", context=ctx)

    ctx["sync_your_episodes_oob"] = True
    return templates.TemplateResponse(request, "partials/feed.html", context=ctx)


async def play_episode(request: Request) -> Response:
    templates: Jinja2Templates = request.app.state.templates
    store = request.app.state.store
    spotify_client = request.app.state.spotify_client
    episode_id = request.path_params["episode_id"]

    context_prefix = request.query_params.get("context", "feed").strip().lower()
    if context_prefix not in ("feed", "your"):
        context_prefix = "feed"

    episode = store.get_episode(episode_id)
    resume_ms = (
        episode.resume_position_ms
        if episode is not None
        and episode.playback_status == "in_progress"
        and episode.resume_position_ms > 0
        else None
    )
    external_url = episode.external_url if episode is not None else ""
    ep_label = f'"{episode.name}"' if episode is not None else "episode"

    ctx = _base_context(request)
    ctx.update(
        {
            "episode_id": episode_id,
            "context_prefix": context_prefix,
            "playing": False,
            "play_title": "",
            "play_toast": "",
            "play_error": "",
            "external_url": external_url,
            "show_token_prompt_oob": False,
        }
    )

    try:
        device_name = await spotify_client.play_episode(episode_id, position_ms=resume_ms)
    except TokenExpiredError as exc:
        store.set_sync_meta(
            {
                "last_sync_status": "token_expired",
                "last_sync_error": str(exc),
            }
        )
        ctx = _base_context(request)
        ctx.update(
            {
                "episode_id": episode_id,
                "context_prefix": context_prefix,
                "playing": False,
                "play_title": "",
                "play_toast": "",
                "play_error": "Token expired — paste a fresh token above.",
                "external_url": external_url,
                "show_token_prompt_oob": True,
            }
        )
        return templates.TemplateResponse(
            request, "partials/play_episode_button.html", context=ctx
        )
    except (SpotifyAPIError, AuthError) as exc:
        ctx["play_error"] = str(exc)
        return templates.TemplateResponse(
            request, "partials/play_episode_button.html", context=ctx
        )

    target_label = f" on {device_name}" if device_name else " on Spotify"
    resumed_suffix = " (resumed)" if resume_ms else ""
    ctx["playing"] = True
    ctx["play_title"] = f"Playing{target_label}"
    ctx["play_toast"] = f"Playing {ep_label}{target_label}{resumed_suffix}."
    return templates.TemplateResponse(
        request, "partials/play_episode_button.html", context=ctx
    )


async def trigger_charts_sync(request: Request) -> Response:
    templates: Jinja2Templates = request.app.state.templates
    store = request.app.state.store
    sync_service = request.app.state.sync_service

    form = await request.form()
    chart_source = _normalize_chart_source(
        str(form.get("chart_source") or request.query_params.get("source") or "")
    )

    await sync_service.sync_charts_only()
    ctx = _base_context(request)
    ctx.update(_charts_context(store, chart_source))
    return templates.TemplateResponse(request, "partials/charts.html", context=ctx)


async def manual_token_form(request: Request) -> Response:
    templates: Jinja2Templates = request.app.state.templates
    ctx = _base_context(request)
    ctx["show_token_prompt"] = True
    ctx["manual_prompt_dismissible"] = True
    return templates.TemplateResponse(request, "partials/token_prompt.html", context=ctx)


async def dismiss_token_form(request: Request) -> Response:
    return HTMLResponse('<div id="token-prompt-slot"></div>')


async def submit_manual_token(request: Request) -> Response:
    templates: Jinja2Templates = request.app.state.templates
    settings = request.app.state.settings
    auth_provider = request.app.state.auth_provider
    sync_service = request.app.state.sync_service
    store = request.app.state.store

    if settings.auth_mode != "manual" or not isinstance(auth_provider, ManualAuthProvider):
        return HTMLResponse(
            "Manual token updates are only enabled when AUTH_MODE=manual.",
            status_code=400,
        )

    form = await request.form()
    raw_token = str(form.get("access_token") or "")
    current_sort = _normalize_sort(str(form.get("sort") or ""), default="release_date")
    your_sort = _normalize_sort(str(form.get("your_sort") or ""), default="added")
    chart_source = _normalize_chart_source(str(form.get("chart_source") or ""))

    try:
        auth_provider.update_access_token(raw_token)
    except ValueError as exc:
        ctx = _base_context(request)
        ctx["show_token_prompt"] = True
        ctx["token_form_error"] = str(exc)
        return templates.TemplateResponse(request, "partials/token_prompt.html", context=ctx)

    # Immediately retry sync with the fresh token so the user doesn't have to click twice
    result = await sync_service.sync_all(include_charts=True)

    ctx = _base_context(request)
    ctx.update(
        {
            "current_sort": current_sort,
            "your_sort": your_sort,
            "sync_result": result,
            "token_saved": True,
            "shows": store.list_shows(),
            "episodes": store.query_episodes(sort_by=current_sort),
            "saved_episodes": store.list_saved_episodes(sort_by=your_sort),
        }
    )
    ctx.update(_charts_context(store, chart_source))
    return templates.TemplateResponse(request, "partials/sync_response.html", context=ctx)


async def auth_login(request: Request) -> Response:
    settings = request.app.state.settings
    auth_provider = request.app.state.auth_provider

    if settings.auth_mode != "oauth" or not isinstance(auth_provider, OAuthAuthProvider):
        msg = quote(
            "OAuth login is disabled in AUTH_MODE=manual (firewall-safe mode never contacts accounts.spotify.com)."
        )
        return RedirectResponse(url=f"/?error={msg}", status_code=302)

    try:
        authorize_url = auth_provider.build_authorize_url()
    except AuthConfigurationError as exc:
        return RedirectResponse(url=f"/?error={quote(str(exc))}", status_code=302)

    return RedirectResponse(url=authorize_url, status_code=302)


async def auth_callback(request: Request) -> Response:
    settings = request.app.state.settings
    auth_provider = request.app.state.auth_provider
    sync_service = request.app.state.sync_service

    if settings.auth_mode != "oauth" or not isinstance(auth_provider, OAuthAuthProvider):
        return RedirectResponse(
            url=f"/?error={quote('OAuth callback is only available in AUTH_MODE=oauth.')}",
            status_code=302,
        )

    error = request.query_params.get("error")
    if error:
        return RedirectResponse(
            url=f"/?error={quote(f'Spotify authorization failed: {error}')}",
            status_code=302,
        )

    code = request.query_params.get("code", "")
    state = request.query_params.get("state", "")
    if not code:
        return RedirectResponse(
            url=f"/?error={quote('Missing authorization code in Spotify callback.')}",
            status_code=302,
        )

    try:
        await auth_provider.exchange_code(code=code, state=state)
    except AuthError as exc:
        return RedirectResponse(url=f"/?error={quote(str(exc))}", status_code=302)

    # Bootstrap library immediately after successful OAuth authorization
    await sync_service.sync_all(include_charts=True)
    return RedirectResponse(
        url=f"/?notice={quote('Spotify connected and podcasts synced!')}",
        status_code=302,
    )


async def health(request: Request) -> JSONResponse:
    settings = request.app.state.settings
    sync_state = request.app.state.store.get_sync_state()
    return JSONResponse(
        {
            "status": "ok",
            "auth_mode": settings.auth_mode,
            "mock_data": settings.mock_data,
            "shows": sync_state.show_count,
            "episodes": sync_state.episode_count,
            "saved_episodes": sync_state.saved_episode_count,
            "last_synced_at": sync_state.last_synced_at,
        }
    )


def build_routes() -> list[BaseRoute]:
    return [
        Mount("/static", app=StaticFiles(directory=str(STATIC_DIR)), name="static"),
        Route("/", index, methods=["GET"]),
        Route("/partials/feed", partial_feed, methods=["GET"]),
        Route("/partials/your-episodes", partial_your_episodes, methods=["GET"]),
        Route("/partials/charts", partial_charts, methods=["GET"]),
        Route("/sync", trigger_sync, methods=["POST"]),
        Route("/sync/charts", trigger_charts_sync, methods=["POST"]),
        Route("/episodes/{episode_id}/save", save_episode, methods=["POST"]),
        Route("/episodes/{episode_id}/remove", remove_episode, methods=["POST"]),
        Route("/episodes/{episode_id}/played", toggle_episode_played, methods=["POST"]),
        Route("/episodes/{episode_id}/play", play_episode, methods=["POST"]),
        Route("/auth/manual-token/form", manual_token_form, methods=["GET"]),
        Route("/auth/manual-token/dismiss", dismiss_token_form, methods=["GET"]),
        Route("/auth/manual-token", submit_manual_token, methods=["POST"]),
        Route("/auth/login", auth_login, methods=["GET"]),
        Route("/auth/callback", auth_callback, methods=["GET"]),
        Route("/health", health, methods=["GET"]),
    ]

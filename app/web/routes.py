"""Starlette HTTP + HTMX routes for the podcast dashboard, sync, and auth flows."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from urllib.parse import quote

from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.routing import Route
from starlette.templating import Jinja2Templates

from app.auth.base import AuthConfigurationError, AuthError, TokenExpiredError
from app.auth.manual import ManualAuthProvider
from app.auth.oauth import OAuthAuthProvider
from app.spotify.client import SpotifyAPIError
from app.web.filters import (
    artwork_gradient,
    format_duration,
    format_release_date,
    format_timestamp,
    show_initials,
    truncate_snippet,
)

TEMPLATES_DIR = Path(__file__).resolve().parent.parent.parent / "templates"


def create_templates() -> Jinja2Templates:
    templates = Jinja2Templates(directory=str(TEMPLATES_DIR))
    templates.env.filters["duration"] = format_duration
    templates.env.filters["release_date"] = format_release_date
    templates.env.filters["timestamp"] = format_timestamp
    templates.env.filters["snippet"] = truncate_snippet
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

    ctx = _base_context(request)
    ctx.update(
        {
            "active_tab": active_tab,
            "shows": store.list_shows(),
            "episodes": store.query_episodes(),
            "saved_episodes": store.list_saved_episodes(),
            "uk_charts": store.get_charts("gb"),
            "us_charts": store.get_charts("us"),
        }
    )
    return templates.TemplateResponse(request, "index.html", context=ctx)


async def partial_feed(request: Request) -> Response:
    templates: Jinja2Templates = request.app.state.templates
    store = request.app.state.store

    ctx = _base_context(request)
    ctx.update(
        {
            "episodes": store.query_episodes(),
        }
    )
    return templates.TemplateResponse(request, "partials/feed.html", context=ctx)


async def partial_your_episodes(request: Request) -> Response:
    templates: Jinja2Templates = request.app.state.templates
    store = request.app.state.store

    ctx = _base_context(request)
    ctx.update(
        {
            "saved_episodes": store.list_saved_episodes(),
        }
    )
    return templates.TemplateResponse(request, "partials/your_episodes.html", context=ctx)


async def partial_charts(request: Request) -> Response:
    templates: Jinja2Templates = request.app.state.templates
    store = request.app.state.store

    ctx = _base_context(request)
    ctx.update(
        {
            "uk_charts": store.get_charts("gb"),
            "us_charts": store.get_charts("us"),
        }
    )
    return templates.TemplateResponse(request, "partials/charts.html", context=ctx)


async def trigger_sync(request: Request) -> Response:
    templates: Jinja2Templates = request.app.state.templates
    store = request.app.state.store
    sync_service = request.app.state.sync_service

    result = await sync_service.sync_all(include_charts=True)

    ctx = _base_context(request)
    ctx.update(
        {
            "sync_result": result,
            "shows": store.list_shows(),
            "episodes": store.query_episodes(),
            "saved_episodes": store.list_saved_episodes(),
            "uk_charts": store.get_charts("gb"),
            "us_charts": store.get_charts("us"),
        }
    )
    return templates.TemplateResponse(request, "partials/sync_response.html", context=ctx)


async def save_episode(request: Request) -> Response:
    templates: Jinja2Templates = request.app.state.templates
    store = request.app.state.store
    spotify_client = request.app.state.spotify_client
    episode_id = request.path_params["episode_id"]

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
    ctx["saved_episodes"] = store.list_saved_episodes()
    return templates.TemplateResponse(request, "partials/save_episode_button.html", context=ctx)


async def remove_episode(request: Request) -> Response:
    templates: Jinja2Templates = request.app.state.templates
    store = request.app.state.store
    spotify_client = request.app.state.spotify_client
    episode_id = request.path_params["episode_id"]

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
    ctx.update(
        {
            "saved_episodes": store.list_saved_episodes(),
            "episodes": store.query_episodes(),
            "remove_error": remove_error,
            "show_token_prompt_oob": show_token_prompt_oob,
            "sync_feed_oob": not remove_error,
        }
    )
    return templates.TemplateResponse(request, "partials/your_episodes.html", context=ctx)


async def trigger_charts_sync(request: Request) -> Response:
    templates: Jinja2Templates = request.app.state.templates
    store = request.app.state.store
    sync_service = request.app.state.sync_service

    await sync_service.sync_charts_only()
    ctx = _base_context(request)
    ctx.update(
        {
            "uk_charts": store.get_charts("gb"),
            "us_charts": store.get_charts("us"),
        }
    )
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
            "sync_result": result,
            "token_saved": True,
            "shows": store.list_shows(),
            "episodes": store.query_episodes(),
            "saved_episodes": store.list_saved_episodes(),
            "uk_charts": store.get_charts("gb"),
            "us_charts": store.get_charts("us"),
        }
    )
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


def build_routes() -> list[Route]:
    return [
        Route("/", index, methods=["GET"]),
        Route("/partials/feed", partial_feed, methods=["GET"]),
        Route("/partials/your-episodes", partial_your_episodes, methods=["GET"]),
        Route("/partials/charts", partial_charts, methods=["GET"]),
        Route("/sync", trigger_sync, methods=["POST"]),
        Route("/sync/charts", trigger_charts_sync, methods=["POST"]),
        Route("/episodes/{episode_id}/save", save_episode, methods=["POST"]),
        Route("/episodes/{episode_id}/remove", remove_episode, methods=["POST"]),
        Route("/auth/manual-token/form", manual_token_form, methods=["GET"]),
        Route("/auth/manual-token/dismiss", dismiss_token_form, methods=["GET"]),
        Route("/auth/manual-token", submit_manual_token, methods=["POST"]),
        Route("/auth/login", auth_login, methods=["GET"]),
        Route("/auth/callback", auth_callback, methods=["GET"]),
        Route("/health", health, methods=["GET"]),
    ]

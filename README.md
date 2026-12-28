# Top Podcast Tracker

A personal Spotify podcast dashboard built with **Python 3.15**, **Starlette**, **HTMX**, **Tailwind CSS**, and **SQLite**. It syncs all podcasts you follow on Spotify into a fast local cache, renders a unified newest-first episode feed with playback status (`Unplayed` / `In Progress` / `Played`), and displays the **Top 20 UK & US Spotify Podcast Charts** side-by-side.

## Features
- **Dual Auth Architecture (`AUTH_MODE`)** designed for corporate firewalls:
  - `AUTH_MODE=manual`: **Never** contacts `accounts.spotify.com`. Reads `SPOTIFY_ACCESS_TOKEN` from `.env` and surfaces an inline UI prompt to paste a fresh token on `401 Unauthorized` without restarting the server.
  - `AUTH_MODE=oauth`: Full Spotify Authorization Code Flow (`/auth/login` + `/auth/callback`) with secure `refresh_token` persistence and automatic access token refresh.
- **Resilient Spotify Sync:** Paginates `GET /v1/me/shows`, fetches recent episodes per show via `GET /v1/shows/{id}/episodes?limit=5` with bounded concurrency (`MAX_CONCURRENCY=4`) and `429 Retry-After` backoff, and syncs your **Your Episodes** playlist (`GET /v1/me/episodes`) and saved state (`GET /v1/me/library/contains`).
- **Instant SQLite Cache + Background Sync:** Page loads read locally from SQLite, with a **Sync Now** button and a configurable background refresh interval (default **60 minutes**).
- **Clean 3-Tab Dashboard:**
  - **Latest Episodes:** Minimalist newest-first feed across all followed shows (podcast name, episode title, release date with relative timeframe, duration, playback badge when `user-read-playback-position` is granted, **Add to Episodes**, and **Open in Spotify**).
  - **Your Episodes:** Dedicated tab synced with your Spotify *Your Episodes* playlist, with two-way **Add to Episodes** / **Remove** sync.
  - **Top 20 UK & US Charts:** Side-by-side chart tab (`podcastcharts.byspotify.com/api/charts/top-podcasts`) with rank movement indicators and "Following" badges.
- **Firewall-Friendly Artwork Fallback:** Automatically renders color-coded monogram covers if `i.scdn.co` is blocked on your corporate network, while showing real Spotify artwork off-network.
- **Offline Mock Mode:** Set `MOCK_DATA=true` to run the full dashboard offline with realistic sample shows, episodes, and charts.

---

## Quick Start (Python 3.15 + `uv`)

```bash
cd /home/followcrom/projects/tpt
source .venv/bin/activate
uv run uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

### Option 1: Try Immediately with Mock Data (No Token Needed)
```bash
MOCK_DATA=true uv run uvicorn app.main:app --host 127.0.0.1 --port 8000
```
Open `http://127.0.0.1:8000` in your browser.

---

## Mode A: Running Locally Behind a Corporate Firewall (`AUTH_MODE=manual`)

When `accounts.spotify.com` is blocked (TLS reset) while `api.spotify.com` is reachable:

1. Ensure `.env` has:
   ```dotenv
   AUTH_MODE=manual
   MOCK_DATA=false
   SPOTIFY_ACCESS_TOKEN=<paste-token-here>
   ```

2. **Mint a fresh access token off-network** (via mobile hotspot or SSH to your VPS) using a previously issued Spotify `refresh_token`:
   ```bash
   curl -sS -X POST https://accounts.spotify.com/api/token \
     -u "${SPOTIFY_CLIENT_ID}:${SPOTIFY_CLIENT_SECRET}" \
     -d grant_type=refresh_token \
     -d "refresh_token=${SPOTIFY_REFRESH_TOKEN}" | python3 -c 'import json,sys; print(json.load(sys.stdin)["access_token"])'
   ```
   *(If you don't have a `refresh_token` yet, complete a one-time OAuth login off-network in `AUTH_MODE=oauth`, or visit `https://accounts.spotify.com/authorize?client_id=<CLIENT_ID>&response_type=code&redirect_uri=http://127.0.0.1:8000/auth/callback&scope=user-library-read%20user-library-modify%20user-read-playback-position` and exchange the returned `code` with `grant_type=authorization_code`.)*

3. Start the dashboard:
   ```bash
   uv run uvicorn app.main:app --host 127.0.0.1 --port 8000
   ```

4. **Handling 60-minute token expiry without restarting:**
   When `api.spotify.com` returns `401 Unauthorized`, the dashboard displays an amber banner where you can paste a newly minted `SPOTIFY_ACCESS_TOKEN` and click **Save Token & Sync** (or click **Update Token** in the header at any time). `AUTH_MODE=manual` never makes outbound requests to `accounts.spotify.com`.

---

## Mode B: Production / Off-Firewall Setup (`AUTH_MODE=oauth`)

1. Open the [Spotify Developer Dashboard](https://developer.spotify.com/dashboard), create or select an app, and add your **Redirect URI**:
   - Local OAuth testing: `http://127.0.0.1:8000/auth/callback` *(Spotify rejects `localhost` — always use `127.0.0.1`)*
   - Production VPS: `https://<YOUR_DOMAIN>/auth/callback`

2. Configure `.env`:
   ```dotenv
   AUTH_MODE=oauth
   MOCK_DATA=false
   SPOTIFY_CLIENT_ID=your_client_id
   SPOTIFY_CLIENT_SECRET=your_client_secret
   SPOTIFY_REDIRECT_URI=https://<YOUR_DOMAIN>/auth/callback
   OAUTH_TOKEN_FILE=data/oauth_tokens.json
   SYNC_INTERVAL_MINUTES=60
   ```

3. Start the server and visit `/auth/login` (or click **Connect Spotify** in the header) once to grant `user-library-read`, `user-library-modify`, and `user-read-playback-position`.
   The refresh token is saved to `OAUTH_TOKEN_FILE` with `0600` permissions (excluded by `.gitignore`) and access tokens refresh automatically before expiry or on `401`.

---

## Production Deployment (Ubuntu VPS behind Nginx)

Sample configs are included in `deploy/`:
- [`deploy/tpt.service`](deploy/tpt.service) — `systemd` unit running Uvicorn bound to `127.0.0.1:8000`
- [`deploy/nginx.conf`](deploy/nginx.conf) — Nginx reverse proxy config (ready for Certbot HTTPS and optional HTTP Basic Auth)

Health check endpoint for monitoring:
```bash
curl http://127.0.0.1:8000/health
```

---

## Running Tests

```bash
uv run pytest
```

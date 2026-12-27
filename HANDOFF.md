# Project Handoff — Top Podcast Tracker

Snapshot of current state and next steps so we can pick right back up.

## Current State (Working & Verified)
- **Runtime:** Python **3.15.3** in `.venv` (installed via `uvx uv@latest python install 3.15`; local `uv 0.9.7` only indexed `3.15.0a1`).
- **Tests:** `15/15` passing via `.venv/bin/pytest -v`.
- **Database:** SQLite (WAL mode) configured in `.env` (`DATABASE_PATH` — note local `.env` uses `data/tpt.db`).
- **3 Dashboard Tabs:**
  1. **Latest Episodes** — Minimalist newest-first list across all followed shows (podcast name, episode name, release date + relative timeframe, duration, playback badge when `resume_point` is returned, **Add to Episodes**, **Open in Spotify**). No search bar, show filter, description, or publisher text.
  2. **Your Episodes** — Dedicated tab synced from `GET /v1/me/episodes` with live count badge, **Remove** (`DELETE /v1/me/library`), and two-way HTMX sync with the Latest Episodes tab.
  3. **Top 20 Charts (UK & US)** — Side-by-side UK & US Top 20 fetched from `https://podcastcharts.byspotify.com/api/charts/top-podcasts?region=gb|us`.

## Known Corporate Network Findings
- **Blocked (TLS connection reset):** `accounts.spotify.com` and `i.scdn.co` (Spotify artwork CDN).
  - `AUTH_MODE=manual` never contacts `accounts.spotify.com`.
  - Cover images gracefully fall back to deterministic gradient initial tiles on error locally, and load real Spotify artwork off-network / in production.
- **Reachable:** `api.spotify.com` and `podcastcharts.byspotify.com`.

## Where to Pick Up Next
1. **Create a new Spotify Developer App (`Top Podcast Tracker`) off-network:**
   - Redirect URIs (never `localhost`):
     - `http://127.0.0.1:8000/auth/callback`
     - `https://<YOUR_DOMAIN>/auth/callback` (when ready for VPS)
   - **Required scopes:** `user-library-read`, `user-library-modify`, `user-read-playback-position`
   - **Optional future scopes:** `user-read-private`, `user-read-playback-state`, `user-modify-playback-state`
2. **Mint a fresh token with all required scopes** (the previous manual token lacked `user-read-playback-position`, which is why Spotify omitted `resume_point` on all episodes).
3. **Verify on local dev:**
   - Start server: `.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000`
   - Click **Sync Now** and confirm Played / In Progress / Unplayed badges and **Your Episodes** match Spotify.
4. **Open design decisions / next features:**
   - Decide whether to add a **local-only "Mark as played"** toggle in SQLite (Spotify Web API has no endpoint to mark episodes played).
   - Optional: **Follow / Unfollow** button on the UK & US Top 20 Charts tab.
   - Deploy to Ubuntu VPS behind Nginx in `AUTH_MODE=oauth` using `deploy/tpt.service` and `deploy/nginx.conf`.

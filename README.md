# Top Podcast Tracker

A personal Spotify podcast dashboard built with **Python 3.15**, **Starlette**, **HTMX**, **Tailwind CSS**, plain CSS (`static/styles.css`), and **SQLite**. It syncs all podcasts you follow on Spotify into a fast local cache, renders a compact inbox feed with playback progress and one-click Spotify Connect playback, and displays multi-platform **Top 20 Podcast Charts** side-by-side.

## Features
- **Dual Auth Architecture (`AUTH_MODE`)** designed for corporate firewalls:
  - `AUTH_MODE=manual`: **Never** contacts `accounts.spotify.com`. Reads `SPOTIFY_ACCESS_TOKEN` from `.env` and surfaces an inline UI prompt to paste a fresh token on `401 Unauthorized` without restarting the server.
  - `AUTH_MODE=oauth`: Full Spotify Authorization Code Flow (`/auth/login` + `/auth/callback`) with secure `refresh_token` persistence (`0600`) and automatic access token refresh.
- **Resilient Spotify Sync:** Paginates `GET /v1/me/shows`, fetches recent episodes per show via `GET /v1/shows/{id}/episodes?limit=5` with bounded concurrency (`MAX_CONCURRENCY=4`) and `429 Retry-After` backoff, and syncs your **Your Episodes** playlist (`GET /v1/me/episodes`) and saved state (`GET /v1/me/library/contains`).
- **Instant SQLite Cache + Background Sync:** Page loads read locally from SQLite (WAL mode), with a **Sync** button and a configurable background refresh interval (default **60 minutes**).
- **Compact Inbox UI with Hero Banner & Sticky Nav:**
  - **Latest Episodes:** Unified newest-first feed across all followed shows, sortable by **Release date**, **Added to list**, or **Podcast**, with clickable check-circles to toggle Played ↔ Unplayed (persisted locally across syncs), **Play on Spotify Connect** (resumes in-progress episodes on your active Spotify device), **Bookmark** (two-way sync with *Your Episodes*), and **Open in Spotify**.
  - **Your Episodes:** Dedicated tab synced with your Spotify *Your Episodes* playlist, with matching inbox styling, sorting, playback, and removal.
  - **Top 20 Charts:** Multi-source side-by-side charts switcher covering **Spotify Top 20** (UK & US), **Spotify Trending** (UK & US), **Apple Podcasts** (UK & US), and **Pocket Casts** (Trending Now & Most Popular), with automatic **Following** badges and **Find on Spotify** search links.
- **Firewall-Friendly Artwork Fallback:** Automatically renders color-coded monogram covers if `i.scdn.co` is blocked on your corporate network, while showing real artwork off-network.
- **Offline Mock Mode:** Set `MOCK_DATA=true` to run the full dashboard offline with realistic sample shows, episodes, and charts.

---

## Quick Start (Python 3.15 + `uv`)

```bash
cd /home/followcrom/projects/tpt
uv sync
uv run uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

### Try Immediately with Mock Data (No Token Needed)
```bash
MOCK_DATA=true uv run uvicorn app.main:app --host 127.0.0.1 --port 8000
```
Open `http://127.0.0.1:8000` in your browser.

---

## Mode A: Running Locally Behind a Corporate Firewall (`AUTH_MODE=manual`)

When `accounts.spotify.com` is blocked (TLS reset) while `api.spotify.com` is reachable:

1. Copy `.env.example` to `.env` and set:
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

3. Start the dashboard:
   ```bash
   uv run uvicorn app.main:app --host 127.0.0.1 --port 8000
   ```

4. **Handling 60-minute token expiry without restarting:**
   When `api.spotify.com` returns `401 Unauthorized`, the dashboard displays an amber banner where you can paste a newly minted `SPOTIFY_ACCESS_TOKEN` and click **Save Token & Sync** (or open the **Settings** menu → **Update Token** at any time). `AUTH_MODE=manual` never makes outbound requests to `accounts.spotify.com`.

---

## Mode B: Production Deployment (Ubuntu VPS behind Nginx + OAuth)

### 1. DNS & Spotify Redirect URI
1. Add an `A` (and `AAAA` if applicable) DNS record for your subdomain (e.g. `tpt.followcrom.com`) pointing to your VM's IP.
2. In the [Spotify Developer Dashboard](https://developer.spotify.com/dashboard), open your **Top Podcast Tracker** app and add:
   - `https://tpt.followcrom.com/auth/callback`
   *(Never use `localhost`; use `http://127.0.0.1:<PORT>/auth/callback` for local OAuth testing or your HTTPS subdomain in production.)*

### 2. Pick a Free Local Port on the VM
SSH into the VM and list ports already in use:
```bash
ss -tlnp
```
Pick an unused port (e.g. `8001`).

### 3. Clone & Install (pip + venv)
```bash
sudo mkdir -p /opt/tpt && sudo chown "$USER:$USER" /opt/tpt
git clone https://github.com/followcrom/tpt.git /opt/tpt
cd /opt/tpt
python3 -m venv .venv
.venv/bin/pip install --upgrade pip
.venv/bin/pip install -r requirements.txt
```
*(If `python3 -m venv` complains about `ensurepip`, run `sudo apt-get install -y python3-venv` first. If you have `uv` installed on the VM, you can run `uv sync --no-dev` instead.)*

### 4. Configure `.env`
```bash
cp /opt/tpt/.env.example /opt/tpt/.env
chmod 600 /opt/tpt/.env
nano /opt/tpt/.env
```
Set:
```dotenv
AUTH_MODE=oauth
MOCK_DATA=false
SPOTIFY_CLIENT_ID=<your_client_id>
SPOTIFY_CLIENT_SECRET=<your_client_secret>
SPOTIFY_REDIRECT_URI=https://tpt.followcrom.com/auth/callback
OAUTH_TOKEN_FILE=data/oauth_tokens.json
DATABASE_PATH=data/tpt.db
SYNC_INTERVAL_MINUTES=60
APP_HOST=127.0.0.1
APP_PORT=<your_free_port>
```

### 5. Install & Start the `systemd` Service
Update `User`/`Group` in [`deploy/tpt.service`](deploy/tpt.service) if needed, then:
```bash
sudo cp /opt/tpt/deploy/tpt.service /etc/systemd/system/tpt.service
sudo systemctl daemon-reload
sudo systemctl enable --now tpt
sudo systemctl status tpt
curl http://127.0.0.1:<your_free_port>/health
```

### 6. Configure Nginx + HTTP Basic Auth + HTTPS
```bash
sudo apt-get update && sudo apt-get install -y apache2-utils
sudo htpasswd -c /etc/nginx/.htpasswd_tpt <your-username>

sudo cp /opt/tpt/deploy/nginx.conf /etc/nginx/sites-available/tpt
sudo nano /etc/nginx/sites-available/tpt   # verify server_name and proxy_pass port
sudo ln -s /etc/nginx/sites-available/tpt /etc/nginx/sites-enabled/tpt
sudo nginx -t && sudo systemctl reload nginx

sudo certbot --nginx -d tpt.followcrom.com
```

### 7. One-Time Spotify Authorization
Open `https://tpt.followcrom.com`, sign in with your HTTP Basic Auth credentials, and click **Connect Spotify** (via the Settings gear icon or `/auth/login`).
This requests `user-library-read`, `user-library-modify`, `user-read-playback-position`, `user-modify-playback-state`, and `user-read-playback-state`, saves the refresh token to `data/oauth_tokens.json` (`0600`), and runs your initial sync.

### Updating Later
```bash
cd /opt/tpt && git pull && .venv/bin/pip install -r requirements.txt && sudo systemctl restart tpt
```

---

## Running Tests

```bash
uv run pytest
```

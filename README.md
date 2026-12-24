# SELFgaming

Self-hosted dashboard for PlayStation Network trophies and Steam achievements,
with combined play-time statistics per day.

![SELFgaming dashboard](selfgaming/demo.png)

## Features

- **Dashboard** — unified PSN + Steam games table with source filters
  (All / PSN / Steam), search, PSN game icons and sortable columns: name,
  source, platform, progress, play time and last played time
- **Player & play time** — trophy level and counts, separate total play time
  for PSN and Steam, today/week/month totals, and a unified PSN + Steam play
  time calendar with daily and monthly totals, day details and range selection
- **Activity** — weekly trophy activity heatmap, recent trophies, recent Steam
  achievements, rarest PSN trophies and rarest Steam achievements
- **Game detail** — PSN trophy list with friend comparison; separate Steam
  achievement list (name, description, global %, unlock date, hidden state)
  with today/week/month play time
- **Friends leaderboard** — compare PSN trophy progress with friends
- **Auto sync** — daily PSN and Steam sync with catch-up after downtime,
  retries with backoff and credential alerts
  > **Note:** Friend sync is manual-only, by design, for your safety
- **Manual play time** — set play time for PSN games without PSN tracking
- **Telegram notifications** — alerts when NPSSO becomes invalid

Steam has no bronze/silver/gold/platinum trophy tiers, so its achievements are
stored and displayed separately from PSN trophies. Games present on both
platforms remain separate source entries, and their play time is summed in the
calendar and totals. Games with no achievements show a clear "no achievements"
message, and Steam icons are loaded from the Steam community CDN.

## Quick Start (Docker)

```bash
git clone https://github.com/TripShuti/SELFgaming.git
cd SELFgaming
cp .env.example .env   # optional: set SELFGAMING_API_KEY for the read-only API
docker build -t selfgaming:latest .
docker run -d --name selfgaming --restart unless-stopped \
  -p 8430:8430 \
  -v ~/.config/selfgaming:/root/.config/selfgaming \
  -v /etc/localtime:/etc/localtime:ro \
  -v /etc/timezone:/etc/timezone:ro \
  --env-file .env \
  selfgaming:latest
```

Open [http://localhost:8430/auth](http://localhost:8430/auth), enter your NPSSO
cookie and, optionally, Steam Web API credentials.

Alternatively, use Docker Compose (same port, volumes and environment):

```bash
docker compose up -d --build
```

### Getting your NPSSO

1. Log into [my.playstation.com](https://my.playstation.com)
2. Visit `ca.account.sony.com/api/v1/ssocookie`
3. Copy the 64-character NPSSO value from the JSON response
4. Paste it on `/auth` and click **Validate & Save**; use **Sync now** on
   `/auth` to trigger a manual trophy sync at any time

### Connecting Steam

1. Create a free Steam Web API key at
   [steamcommunity.com/dev/apikey](https://steamcommunity.com/dev/apikey).
2. Make sure your Steam profile **Game details** privacy is public.
3. On `/auth`, enter the API key and your SteamID64 (or a full profile URL,
   including custom `/id/<name>` URLs).
4. Use **Sync now** on `/auth` for a manual Steam sync, or enable the daily
   schedule under **Auto Sync Schedule**.

The first Steam sync records a baseline total for every game without writing
the whole historical total into today's calendar. Subsequent syncs record only
the play-time delta, attributed to the local date of `rtime_last_played`.
Missed days are not reconstructed into per-day history.

## Manual Setup

```bash
pip install ".[web]"
python -m selfgaming.web
```

The web server listens on port `8430` (`0.0.0.0:8430`).

## CLI Sync (headless / cron)

```bash
pip install .
selfgaming --sync          # sync PSN trophies
selfgaming --sync-friends   # sync PSN friends leaderboard
selfgaming --sync-all       # both
```

## Configuration

All data is stored in `~/.config/selfgaming/`:
- `config.json` — NPSSO, Steam API key/SteamID, Telegram settings
- `schedule.json` — automatic sync state and retry history
- `trophies.db` — PSN + Steam data in SQLite

If `~/.config/selfgaming/` does not exist but the legacy
`~/.config/psnself/` directory does, SELFgaming reuses the legacy directory
automatically, so an existing server volume keeps working.

> **Note:** The standalone `docker run` command and compose file mount the
> host's `/etc/localtime` and `/etc/timezone` so automatic syncs run in the
> correct local timezone. If that mount does not work on your platform (e.g.
> some Docker Desktop setups), set `TZ=Your/Timezone` in the container
> environment instead.

## Logging

Logs go to the container's stdout/stderr in a single consistent format (the web
app and uvicorn share one handler). `docker compose` rotates them
(`10m` × 3 files); inspect them with:

```bash
docker compose logs -f --tail=200 selfgaming
docker logs -t --since 2h selfgaming
```

Optional environment variables:

- `SELFGAMING_LOG_LEVEL` — `DEBUG`, `INFO` (default), `WARNING` or `ERROR`.
- `SELFGAMING_LOG_FORMAT` — `text` (default) or `json` for structured logs.
- `SELFGAMING_TRUST_PROXY` — set to `1` only behind a trusted reverse proxy so
  client IPs in access logs come from `X-Forwarded-For`.

Credentials (NPSSO, Steam API key, Telegram token, `Authorization` headers)
are never logged; common secret shapes in error messages are redacted. Every
HTTP response includes an `X-Request-ID` header that matches the `req=...`
field in the logs. Sync jobs add a `job=...` id shared by their start, progress,
warnings and completion/error lines.

## Read-only integration API

Set `SELFGAMING_API_KEY` in the container environment (for example in the
untracked `.env` file) and redeploy. The legacy name `PSNSELF_API_KEY` is also
accepted. Requests require `Authorization: Bearer <key>`; this is independent
of the Sony NPSSO cookie. If no key is configured, API endpoints return `503`;
a missing or invalid key returns `401`.

```bash
curl -H "Authorization: Bearer $SELFGAMING_API_KEY" \
  "http://localhost:8430/api/v1/games?q=game&limit=20"
```

PSN endpoints:
- `GET /api/v1/games?q=...&limit=20&offset=0` — case-insensitive PSN library
  search; returns `{ "games": [...], "total": ..., "limit": ..., "offset": ... }`.
- `GET /api/v1/games/{id}` — one PSN game by `np_communication_id`.
- `GET /api/v1/status` — latest local PSN synchronization status.

Steam endpoints:
- `GET /api/v1/steam/games?q=...&limit=20&offset=0` — Steam library search.
- `GET /api/v1/steam/games/{appid}` — Steam game detail including achievements.
- `GET /api/v1/steam/status` — latest Steam sync status and counts.

Game records expose core fields such as `name`, `cover_url`,
`playtime_seconds`, `last_played`, and `updated_at`; PSN games additionally
expose trophy progress/counts and Steam games expose `achievement_total` and
`achievement_unlocked`. Missing PSN playtime is `null`, not zero.

For SELFbase's generic external data-source connection, use search path
`/api/v1/games?limit=20`, query parameter `q`, result-array path `games`, detail
path `/api/v1/games/{id}`, ID field `id`, label field `name`, and an empty detail
result path. Map `playtime_seconds` to a Duration column with seconds → minutes,
`progress` to Number, and `last_played` to Date with ISO-date conversion. Steam
can be added as a second connection using `/api/v1/steam/games`, result-array
`games`, and detail `/api/v1/steam/games/{appid}`. The API key belongs in the
connection's private credential field, not in the base URL.

### Telegram alerts

On `/auth`, enter a Telegram bot token (create one with `@BotFather`) and your
numeric chat ID. Open the bot in Telegram and press **Start** first. You can get
your chat ID from `@userinfobot`. Optionally enter the URL of your SELFgaming
`/auth` page to include it in alerts. Use **Test message**, then **Save** with
notifications enabled. Leaving the token field blank keeps the saved token.

Authentication failures trigger one alert per incident and a site banner;
network failures do not mark NPSSO as invalid. Failed Telegram deliveries retry
at five-minute intervals while the application is running. A successful sync
clears the incident. Credentials stay in the private config file; NPSSO and
Steam API keys are never included in Telegram messages or the public API.

### Automatic sync and recovery after downtime

On `/auth`, **Auto Sync Schedule** has independent toggles for PSN trophies and
Steam play time/achievements. Each schedule runs daily at a random minute
between 23:00 and midnight in the server's local timezone, and the next run is
persisted in `schedule.json`.

After downtime, an overdue run starts about a minute after startup; multiple
missed days require only one sync. A successful manual sync also satisfies an
overdue run. Network failures retry after 5, 15, then 30 minutes (every 30
minutes thereafter). Invalid credentials (NPSSO or Steam Web API key returning
HTTP 401/403) pause retries until the credentials are replaced, and the site
shows an alert. Schedule writes are atomic, and attempts are tracked separately
from success.

## Credits

Built on top of [psnTUI](https://github.com/TripShuti/psnTUI) by TripShuti.

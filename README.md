# SELFgaming

Self-hosted dashboard for PlayStation Network trophies and Steam achievements,
with combined play-time statistics per day.

A web-only fork of [psnTUI](https://github.com/TripShuti/psnTUI), extended with
Steam library/achievement tracking.

## Features

- **Dashboard** — recent trophies and Steam achievements, weekly activity
  heatmap, play-time overview, rarity cards, and a unified PSN + Steam games list
  with PSN/Steam source filters
- **Games** — sortable/searchable list of PSN games and Steam games with their
  own progress views
- **Game detail** — PSN trophy list with friend comparison; separate Steam
  achievement list (name, description, global %, unlock date, hidden state)
  with today/week/month play time
- **Unified play-time calendar** — daily totals, month totals, day details and
  range selection include both PSN and Steam
- **Friends leaderboard** — compare PSN trophy progress with friends
- **Auto sync** — daily PSN and Steam sync with recovery after downtime
  > **Note:** Friend sync is manual-only, by design, for your safety
- **Manual play time** — set play time for PSN games without PSN tracking

Steam has no bronze/silver/gold/platinum trophy tiers, so its achievements are
stored and displayed separately from PSN trophies. Games present on both
platforms remain separate source entries, and their play time is summed in the
calendar and totals.

## Quick Start (Docker)

```bash
git clone https://github.com/TripShuti/selfgaming
cd selfgaming
docker compose up -d
```

Open [http://localhost:8420/auth](http://localhost:8420/auth), enter your NPSSO
cookie and, optionally, Steam Web API credentials.

### Getting your NPSSO

1. Log into [my.playstation.com](https://my.playstation.com)
2. Visit `ca.account.sony.com/api/v1/ssocookie`
3. Copy the 64-character NPSSO value from the JSON response

### Connecting Steam

1. Create a free Steam Web API key at
   [steamcommunity.com/dev/apikey](https://steamcommunity.com/dev/apikey).
2. Make sure your Steam profile **Game details** privacy is public.
3. On `/auth`, enter the API key and your SteamID64 (or a full profile URL,
   including custom `/id/<name>` URLs).
4. Automatic Steam sync runs daily between 23:00 and 00:00 (random minute)
   and can be toggled under **Auto Sync Schedule**.

The first Steam sync records a baseline total for every game without writing
the whole historical total into today's calendar. Subsequent syncs record only
the play-time delta, attributed to the local date of `rtime_last_played`.

## Manual Setup

```bash
pip install ".[web]"
python -m selfgaming.web
```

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

> **Note:** The container mounts your host's `/etc/localtime` so automatic
> syncs run in the correct local timezone. If that mount does not work on your
> platform (e.g. some Docker Desktop setups), set `TZ=Your/Timezone` under
> `environment:` in `docker-compose.yml`.

## Credits

Built on top of [psnTUI](https://github.com/TripShuti/psnTUI) by TripShuti.

## Read-only integration API

Set `SELFGAMING_API_KEY` in your Docker/Dockhand environment and redeploy. The
legacy name `PSNSELF_API_KEY` is also accepted. The API accepts
`Authorization: Bearer <key>` independently of the Sony NPSSO cookie.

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

### Recovery after downtime

Daily PSN trophy sync runs at a random minute between 23:00 and midnight in the
server's local timezone. The next run is persisted in `schedule.json`.
After downtime, an overdue run starts about a minute after startup; multiple
missed days require only one sync. A successful manual sync also satisfies an
overdue run. Network failures retry after 5, 15, then 30 minutes (every 30
minutes thereafter). Invalid NPSSO pauses retries until the token is replaced.
Daily Steam play-time and achievement sync follows the same rule: a random
evening minute, catch-up after downtime, manual-sync satisfaction and backoff
retries after 5, 15, then 30 minutes. An invalid Steam Web API key pauses
retries until credentials are updated. Schedule writes are atomic, and
attempts are tracked separately from success.

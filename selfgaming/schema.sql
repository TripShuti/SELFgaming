CREATE TABLE IF NOT EXISTS games (
    np_communication_id TEXT PRIMARY KEY,
    np_title_id TEXT,
    title_name TEXT NOT NULL,
    title_icon_url TEXT,
    platform TEXT,
    defined_bronze INTEGER DEFAULT 0,
    defined_silver INTEGER DEFAULT 0,
    defined_gold INTEGER DEFAULT 0,
    defined_platinum INTEGER DEFAULT 0,
    earned_bronze INTEGER DEFAULT 0,
    earned_silver INTEGER DEFAULT 0,
    earned_gold INTEGER DEFAULT 0,
    earned_platinum INTEGER DEFAULT 0,
    progress INTEGER DEFAULT 0,
    last_updated_datetime TEXT,
    created_at TEXT DEFAULT (datetime('now')),
    updated_at TEXT DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS trophies (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    np_communication_id TEXT NOT NULL,
    trophy_id INTEGER NOT NULL,
    trophy_name TEXT,
    trophy_detail TEXT,
    trophy_type TEXT,
    trophy_icon_url TEXT,
    trophy_hidden INTEGER DEFAULT 0,
    trophy_group_id TEXT DEFAULT 'default',
    earned INTEGER DEFAULT 0,
    earned_date_time TEXT,
    trophy_rarity TEXT,
    trophy_earn_rate REAL,
    progress INTEGER,
    progress_rate INTEGER,
    UNIQUE(np_communication_id, trophy_id),
    FOREIGN KEY (np_communication_id) REFERENCES games(np_communication_id)
);

CREATE TABLE IF NOT EXISTS game_stats (
    np_communication_id TEXT PRIMARY KEY,
    title_id TEXT,
    total_seconds INTEGER NOT NULL DEFAULT 0,
    play_count INTEGER DEFAULT 0,
    first_played TEXT,
    last_played TEXT,
    FOREIGN KEY (np_communication_id) REFERENCES games(np_communication_id)
);

CREATE TABLE IF NOT EXISTS play_delta_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    np_communication_id TEXT NOT NULL,
    date TEXT NOT NULL,
    delta_seconds INTEGER NOT NULL,
    UNIQUE(np_communication_id, date),
    FOREIGN KEY (np_communication_id) REFERENCES games(np_communication_id)
);

CREATE TABLE IF NOT EXISTS trophy_groups (
    np_communication_id TEXT NOT NULL,
    trophy_group_id TEXT NOT NULL DEFAULT 'default',
    trophy_group_name TEXT,
    PRIMARY KEY (np_communication_id, trophy_group_id),
    FOREIGN KEY (np_communication_id) REFERENCES games(np_communication_id)
);

CREATE TABLE IF NOT EXISTS sync_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at TEXT DEFAULT (datetime('now')),
    finished_at TEXT,
    status TEXT DEFAULT 'running',
    error_message TEXT,
    trophies_added INTEGER DEFAULT 0,
    games_updated INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS friends_cache (
    account_id TEXT PRIMARY KEY,
    online_id TEXT NOT NULL,
    trophy_level INTEGER,
    platinum INTEGER, gold INTEGER, silver INTEGER, bronze INTEGER,
    is_private INTEGER DEFAULT 0,
    fetched_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS friend_game_cache (
    account_id TEXT NOT NULL,
    np_communication_id TEXT NOT NULL,
    progress INTEGER, earned_platinum INTEGER, earned_gold INTEGER,
    earned_silver INTEGER, earned_bronze INTEGER,
    is_private INTEGER DEFAULT 0,
    fetched_at TEXT NOT NULL,
    PRIMARY KEY (account_id, np_communication_id)
);

CREATE TABLE IF NOT EXISTS steam_games (
    appid INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    icon_url TEXT,
    has_stats INTEGER DEFAULT 0,
    family_shared INTEGER DEFAULT 0,
    playtime_forever INTEGER NOT NULL DEFAULT 0,
    playtime_disconnected INTEGER NOT NULL DEFAULT 0,
    playtime_2weeks INTEGER NOT NULL DEFAULT 0,
    playtime_windows INTEGER NOT NULL DEFAULT 0,
    playtime_mac INTEGER NOT NULL DEFAULT 0,
    playtime_linux INTEGER NOT NULL DEFAULT 0,
    rtime_last_played INTEGER,
    total_seconds INTEGER NOT NULL DEFAULT 0,
    achievement_total INTEGER NOT NULL DEFAULT 0,
    achievement_unlocked INTEGER NOT NULL DEFAULT 0,
    achievements_synced_at TEXT,
    updated_at TEXT DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS steam_achievements (
    appid INTEGER NOT NULL,
    api_name TEXT NOT NULL,
    name TEXT,
    description TEXT,
    hidden INTEGER DEFAULT 0,
    icon_url TEXT,
    icon_gray_url TEXT,
    achieved INTEGER DEFAULT 0,
    unlock_time INTEGER,
    global_percent REAL,
    PRIMARY KEY (appid, api_name),
    FOREIGN KEY (appid) REFERENCES steam_games(appid) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS steam_play_delta_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    appid INTEGER NOT NULL,
    date TEXT NOT NULL,
    delta_seconds INTEGER NOT NULL,
    UNIQUE(appid, date),
    FOREIGN KEY (appid) REFERENCES steam_games(appid)
);

CREATE TABLE IF NOT EXISTS steam_sync_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL DEFAULT 'playtime',
    started_at TEXT DEFAULT (datetime('now')),
    finished_at TEXT,
    status TEXT DEFAULT 'running',
    error_message TEXT,
    games_updated INTEGER DEFAULT 0,
    achievements_updated INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS steam_profile (
    steam_id TEXT PRIMARY KEY,
    player_level INTEGER,
    player_xp INTEGER,
    badge_count INTEGER,
    updated_at TEXT DEFAULT (datetime('now'))
);

CREATE VIEW IF NOT EXISTS play_history AS
    SELECT 'psn' AS source,
           pdh.np_communication_id AS external_id,
           g.title_name AS title_name,
           pdh.date AS date,
           pdh.delta_seconds AS delta_seconds
    FROM play_delta_history pdh
    JOIN games g ON g.np_communication_id = pdh.np_communication_id
    UNION ALL
    SELECT 'steam' AS source,
           CAST(sdh.appid AS TEXT) AS external_id,
           sg.name AS title_name,
           sdh.date AS date,
           sdh.delta_seconds AS delta_seconds
    FROM steam_play_delta_history sdh
    JOIN steam_games sg ON sg.appid = sdh.appid;

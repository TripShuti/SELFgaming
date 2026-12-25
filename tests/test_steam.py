from __future__ import annotations

import sqlite3
from datetime import date, datetime

import pytest
from fastapi.testclient import TestClient

from selfgaming import db, db_gamestats, db_steam
from selfgaming.sync import steam_sync
from selfgaming.web.services.stats_service import StatsService


def _seed_steam_game(conn: sqlite3.Connection, appid: int = 620,
                     forever: int = 10, disconnected: int = 0,
                     rtime: int | None = None, name: str = "Portal 2") -> int:
    return db_steam.update_steam_game(conn, {
        "appid": appid, "name": name, "icon_url": None,
        "has_community_visible_stats": True,
        "playtime_forever": forever, "playtime_disconnected": disconnected,
        "rtime_last_played": rtime,
    })


class TestSteamDelta:
    def test_first_sighting_is_baseline_only(self, conn: sqlite3.Connection) -> None:
        ts = int(datetime(2026, 10, 10, 12).timestamp())
        delta = _seed_steam_game(conn, forever=120, rtime=ts)
        conn.commit()
        assert delta == 0
        assert conn.execute("SELECT COUNT(*) FROM steam_play_delta_history").fetchone()[0] == 0
        row = db_steam.get_steam_game(conn, 620)
        assert row["total_seconds"] == 120 * 60

    def test_positive_delta_attributed_to_last_played_date(self, conn: sqlite3.Connection) -> None:
        _seed_steam_game(conn, forever=100)
        ts = int(datetime(2026, 10, 12, 15).timestamp())
        delta = _seed_steam_game(conn, forever=110, disconnected=5, rtime=ts)
        conn.commit()
        assert delta == 15 * 60
        row = conn.execute("SELECT date, delta_seconds FROM steam_play_delta_history").fetchone()
        assert row["date"] == "2026-10-12"
        assert row["delta_seconds"] == 900

    def test_negative_delta_ignored_and_total_not_decreased(self, conn: sqlite3.Connection) -> None:
        _seed_steam_game(conn, forever=100)
        conn.commit()
        delta = _seed_steam_game(conn, forever=80, rtime=1700000000)
        conn.commit()
        assert delta == 0
        assert db_steam.get_steam_game(conn, 620)["total_seconds"] == 6000
        assert conn.execute("SELECT COUNT(*) FROM steam_play_delta_history").fetchone()[0] == 0


class TestSteamAchievements:
    def test_replace_and_query(self, conn: sqlite3.Connection) -> None:
        _seed_steam_game(conn)
        conn.commit()
        total, unlocked = db_steam.replace_steam_achievements(conn, 620, [
            {"api_name": "A", "name": "First", "description": "Desc", "hidden": False,
             "achieved": True, "unlock_time": 1700000000, "global_percent": 50.5},
            {"api_name": "B", "name": "Hidden", "description": "", "hidden": True,
             "achieved": False, "global_percent": 1.2},
        ])
        conn.commit()
        assert (total, unlocked) == (2, 1)
        rows = db_steam.get_steam_achievements(conn, 620)
        assert [r["api_name"] for r in rows] == ["A", "B"]
        game = db_steam.get_steam_game(conn, 620)
        assert game["achievement_total"] == 2
        assert game["achievement_unlocked"] == 1
        assert game["achievements_synced_at"] is not None
        rarest = db_steam.get_rarest_steam_achievements(conn)
        assert len(rarest) == 1 and rarest[0]["api_name"] == "A"

    def test_fetch_game_achievements_merges_sources(self, monkeypatch) -> None:
        def fake_get(path, params):
            if path.startswith("ISteamUserStats/GetSchemaForGame"):
                return {"game": {"availableGameStats": {"achievements": [
                    {"name": "WIN", "displayName": "Winner", "description": "Win",
                     "hidden": 0, "icon": "i", "icongray": "g"},
                ]}}}
            if path.startswith("ISteamUserStats/GetPlayerAchievements"):
                return {"playerstats": {"success": True, "achievements": [
                    {"apiname": "WIN", "achieved": 1, "unlocktime": 1700000000},
                ]}}
            if path.startswith("ISteamUserStats/GetGlobalAchievementPercentagesForApp"):
                return {"achievementpercentages": {"achievements": [
                    {"name": "WIN", "percent": "12.5"},
                ]}}
            raise AssertionError(path)

        monkeypatch.setattr(steam_sync, "_api_get", fake_get)
        result = steam_sync._fetch_game_achievements("key", "76561198000000000", 620)
        assert result is not None and len(result) == 1
        assert result[0]["achieved"] is True
        assert result[0]["unlock_time"] == 1700000000
        assert result[0]["global_percent"] == 12.5


class TestSteamProfile:
    def test_upsert_and_get_profile(self, conn: sqlite3.Connection) -> None:
        db_steam.upsert_steam_profile(conn, "76561198000000000", {
            "player_level": 22, "player_xp": 3670, "badge_count": 13,
        })
        conn.commit()
        profile = db_steam.get_steam_profile(conn)
        assert profile is not None
        assert profile["player_level"] == 22
        assert profile["player_xp"] == 3670
        assert profile["badge_count"] == 13

    def test_fetch_player_profile_uses_badges_endpoint(self, monkeypatch) -> None:
        calls = []

        def fake_get(path, params):
            calls.append((path, params))
            return {"response": {
                "player_level": 22, "player_xp": 3670,
                "badges": [{"badgeid": 1}, {"badgeid": 2}],
            }}

        monkeypatch.setattr(steam_sync, "_api_get", fake_get)
        profile = steam_sync.fetch_player_profile("key", "76561198000000000")
        assert calls[0][0] == "IPlayerService/GetBadges/v1/"
        assert profile == {
            "player_level": 22, "player_xp": 3670, "badge_count": 2,
        }


class TestSteamIcons:
    def test_owned_games_uses_community_assets_icon_url(self, monkeypatch) -> None:
        monkeypatch.setattr(steam_sync, "_api_get", lambda path, params: {
            "response": {"games": [{
                "appid": 570, "name": "Dota 2",
                "img_icon_url": "48eb825bb93787945065b460bdc109e395384ebf",
                "has_community_visible_stats": False,
                "playtime_forever": 10,
            }]},
        })
        games = steam_sync.fetch_owned_games("key", "76561198000000000")
        assert games[0]["icon_url"] == (
            "https://shared.akamai.steamstatic.com/community_assets/images/apps/"
            "570/48eb825bb93787945065b460bdc109e395384ebf.jpg"
        )


class TestCombinedStats:
    def test_dashboard_calendar_and_details_include_steam(self, conn: sqlite3.Connection) -> None:
        from selfgaming import db as db_module
        db_module.upsert_game(conn, {
            "np_communication_id": "NPWR001", "title_name": "PSN Game",
            "platform": "PS5", "defined_bronze": 1, "defined_silver": 0,
            "defined_gold": 0, "defined_platinum": 0, "earned_bronze": 0,
            "earned_silver": 0, "earned_gold": 0, "earned_platinum": 0,
            "progress": 0,
        })
        db_gamestats.update_game_stats(
            conn, "NPWR001", title_id="T", total_seconds=100,
            play_count=1, first_played="2026-10-10T10:00:00Z",
            last_played="2026-10-10T10:00:00Z",
        )
        _seed_steam_game(conn, appid=620, name="Portal 2", forever=10)
        _seed_steam_game(conn, appid=620, name="Portal 2", forever=12,
                         rtime=int(datetime(2026, 10, 10, 12).timestamp()))
        conn.commit()

        ss = StatsService(conn)
        assert db_gamestats.get_combined_total_play_time(conn) == 100 + 12 * 60
        assert db_gamestats.get_combined_play_delta(conn, "2026-10-10", "2026-10-10") == 100 + 120
        daily = db_gamestats.get_combined_daily_play_time(conn, 2026, 10)
        assert daily["2026-10-10"] == 220
        details = ss.get_play_day_details("2026-10-10")
        assert {d["source"] for d in details} == {"psn", "steam"}
        summary = ss.get_playtime_summary(date.today())
        assert summary["total"] != "0m"


class TestSteamRoutes:
    @pytest.fixture
    def client(self, tmp_path, monkeypatch):
        from selfgaming import auth
        from selfgaming.web.app import app
        old_path = db.DB_PATH
        old_config = auth.CONFIG_PATH
        old_db = auth.DB_PATH
        monkeypatch.setattr(auth, "CONFIG_PATH", tmp_path / "config.json")
        monkeypatch.setattr(auth, "DB_PATH", tmp_path / "trophies.db")
        monkeypatch.setattr("selfgaming.web.app._scheduler_loop", lambda: None)
        monkeypatch.setattr("selfgaming.web.scheduler.SCHEDULE_PATH",
                            tmp_path / "schedule.json")
        db.set_db_path(tmp_path / "trophies.db")
        db.init_db()
        conn = db.get_conn()
        _seed_steam_game(conn, appid=620, name="Portal 2", forever=10,
                         rtime=int(datetime(2026, 10, 12, 12).timestamp()))
        conn.commit()
        db_steam.replace_steam_achievements(conn, 620, [
            {"api_name": "A", "name": "Portal Master", "description": "Finish it",
             "hidden": False, "achieved": True, "unlock_time": 1700000000,
             "global_percent": 10.0},
        ])
        conn.commit()
        with TestClient(app) as c:
            yield c
        db.close_conn()
        db.set_db_path(old_path)
        auth.CONFIG_PATH = old_config
        auth.DB_PATH = old_db

    def test_steam_game_page_without_stats_shows_no_achievements(self, client) -> None:
        conn = db.get_conn()
        _seed_steam_game(conn, appid=570, name="Dota 2", forever=100)
        conn.execute("UPDATE steam_games SET has_stats = 0 WHERE appid = 570")
        conn.commit()
        resp = client.get("/steam/game/570")
        assert resp.status_code == 200
        assert "This game has no achievements." in resp.text
        assert "Achievements have not been synced yet" not in resp.text

    def test_steam_game_page_shows_achievements_without_trophy_tiers(self, client) -> None:
        resp = client.get("/steam/game/620")
        assert resp.status_code == 200
        assert "Portal 2" in resp.text
        assert "Portal Master" in resp.text
        assert "Platinum" not in resp.text
        assert client.get("/steam/game/999").status_code == 404

    def test_dashboard_renders_steam_rows_and_cards(self, client) -> None:
        resp = client.get("/")
        assert resp.status_code == 200
        assert "Portal 2" in resp.text
        assert "Steam" in resp.text

    def test_dashboard_player_card_shows_steam_profile(self, client) -> None:
        conn = db.get_conn()
        db_steam.upsert_steam_profile(conn, "76561198000000000", {
            "player_level": 22, "player_xp": 3670, "badge_count": 13,
        })
        conn.commit()
        resp = client.get("/")
        assert resp.status_code == 200
        assert ">22</span> · <span" in resp.text
        assert ">13</span> badges" in resp.text
        assert ">1</span> games" in resp.text

    def test_steam_integration_api(self, client, monkeypatch) -> None:
        monkeypatch.setenv("SELFGAMING_API_KEY", "k")
        headers = {"Authorization": "Bearer k"}
        data = client.get("/api/v1/steam/games?q=portal", headers=headers).json()
        assert data["total"] == 1
        game = data["games"][0]
        assert game["id"] == 620
        assert game["playtime_seconds"] == 600
        detail = client.get("/api/v1/steam/games/620", headers=headers).json()
        assert detail["achievements"][0]["name"] == "Portal Master"
        assert client.get("/api/v1/steam/status", headers=headers).status_code == 200

    def test_steam_sync_endpoint_requires_config(self, client) -> None:
        resp = client.post("/steam/sync")
        assert resp.status_code == 400

    def test_steam_auth_route_validates_and_saves(self, client, monkeypatch) -> None:
        from selfgaming.sync import steam_sync
        from selfgaming.web.routes import steam as steam_routes
        monkeypatch.setattr(steam_sync, "validate_steam_credentials",
                            lambda key, sid: ("76561198000000000", "Tester"))
        monkeypatch.setattr(steam_routes, "start_steam_sync", lambda: None)
        resp = client.post("/auth/steam", data={
            "steam_api_key": "secret", "steam_id": "76561198000000000",
            "steam_sync_enabled": "1", "steam_sync_interval_minutes": "30",
        })
        assert resp.status_code == 200 and "Tester" in resp.text
        from selfgaming import auth
        cfg = auth.load_config()
        assert cfg["steam_id"] == "76561198000000000"
        assert cfg["steam_persona_name"] == "Tester"
        from selfgaming.web.scheduler import _load_schedule
        schedule = _load_schedule()
        assert schedule["steam_sync_enabled"] is True
        assert "steam_sync_interval_minutes" not in schedule
        page = client.get("/auth")
        assert "secret" not in page.text


    def test_steam_schedule_route_toggles_daily_sync(self, client) -> None:
        from selfgaming.web.scheduler import _load_schedule
        resp = client.post("/auth/steam-schedule", data={"steam_daily_sync_enabled": "1"})
        assert resp.status_code == 200 and "enabled" in resp.text
        assert _load_schedule()["steam_sync_enabled"] is True
        resp = client.post("/auth/steam-schedule", data={})
        assert resp.status_code == 200 and "disabled" in resp.text
        assert _load_schedule()["steam_sync_enabled"] is False

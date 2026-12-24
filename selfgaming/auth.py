from __future__ import annotations

import json
from pathlib import Path
from platformdirs import user_config_dir


def _has_state(directory: Path) -> bool:
    return (directory / "config.json").exists() or (directory / "trophies.db").exists()


def _resolve_app_dir() -> Path:
    """Use the SELFgaming config dir, falling back to the legacy psnself one."""
    primary = Path(user_config_dir("selfgaming", ensure_exists=False))
    legacy = Path(user_config_dir("psnself", ensure_exists=False))
    if primary.exists() and _has_state(primary):
        return primary
    if legacy.exists() and _has_state(legacy):
        return legacy
    primary.mkdir(parents=True, exist_ok=True)
    return primary


APP_DIR = _resolve_app_dir()
CONFIG_PATH = APP_DIR / "config.json"
DB_PATH = APP_DIR / "trophies.db"


def get_config_path() -> Path:
    return CONFIG_PATH


def get_db_path() -> Path:
    return DB_PATH


def load_config() -> dict:
    if CONFIG_PATH.exists():
        return json.loads(CONFIG_PATH.read_text())
    return {}


def save_config(config: dict) -> None:
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH.write_text(json.dumps(config, indent=2))
    CONFIG_PATH.chmod(0o600)


def validate_npsso(npsso: str) -> tuple[str, str] | None:
    from psnawp_api import PSNAWP
    from psnawp_api.core.psnawp_exceptions import PSNAWPError
    try:
        psnawp = PSNAWP(npsso_cookie=npsso)
        client = psnawp.me()
        return client.online_id, client.account_id
    except PSNAWPError:
        return None

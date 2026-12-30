"""Environment and .env configuration loader for rinai_app."""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path


def _load_dotenv(env_path: Path) -> None:
    if not env_path.is_file():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        if "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]
        if key and key not in os.environ:
            os.environ[key] = val


@dataclass(frozen=True)
class AppConfig:
    target_ip: str = "192.0.2.30"
    bind_ip: str = "192.0.2.42"
    local_ip: str = "192.0.2.42"
    echonet_port: int = 3610
    target_port: int = 3610
    poll_interval_sec: float = 60.0
    history_sync_interval_sec: float = 900.0
    queue_tick_sec: float = 5.0
    db_path: Path = Path("./data/rinai.db")
    backup_dir: Path = Path("./data/backups")
    backup_keep_days: int = 90
    http_host: str = "0.0.0.0"
    http_port: int = 8101
    nichicon_api_url: str = "http://127.0.0.1:8100"


def load_config(env_path: Path | None = None) -> AppConfig:
    _load_dotenv(env_path or Path(".env"))

    def _get_str(name: str, default: str) -> str:
        val = os.environ.get(name)
        return default if val is None or val == "" else val.strip()

    def _get_int(name: str, default: int) -> int:
        val = os.environ.get(name)
        if val is None or val.strip() == "":
            return default
        return int(val.strip())

    def _get_float(name: str, default: float) -> float:
        val = os.environ.get(name)
        if val is None or val.strip() == "":
            return default
        return float(val.strip())

    bind_ip = _get_str("RINAI_BIND_IP", "192.0.2.42")
    local_ip = _get_str("RINAI_LOCAL_IP", bind_ip)
    echonet_port = _get_int("RINAI_ECHONET_PORT", 3610)
    target_port = _get_int("RINAI_TARGET_PORT", echonet_port)
    nichicon_raw = os.environ.get("RINAI_NICHICON_API_URL")
    nichicon_url = "http://127.0.0.1:8100" if nichicon_raw is None else nichicon_raw.strip()

    return AppConfig(
        target_ip=_get_str("RINAI_TARGET_IP", "192.0.2.30"),
        bind_ip=bind_ip,
        local_ip=local_ip,
        echonet_port=echonet_port,
        target_port=target_port,
        poll_interval_sec=max(5.0, _get_float("RINAI_POLL_INTERVAL_SEC", 60.0)),
        history_sync_interval_sec=max(60.0, _get_float("RINAI_HISTORY_SYNC_INTERVAL_SEC", 900.0)),
        queue_tick_sec=max(1.0, _get_float("RINAI_QUEUE_TICK_SEC", 5.0)),
        db_path=Path(_get_str("RINAI_DB_PATH", "./data/rinai.db")),
        backup_dir=Path(_get_str("RINAI_BACKUP_DIR", "./data/backups")),
        backup_keep_days=max(1, _get_int("RINAI_BACKUP_KEEP_DAYS", 90)),
        http_host=_get_str("RINAI_HTTP_HOST", "0.0.0.0"),
        http_port=_get_int("RINAI_HTTP_PORT", 8101),
        nichicon_api_url=nichicon_url,
    )

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def _default_repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class Settings:
    repo_root: Path
    data_dir: Path
    db_path: Path
    builtin_plugins_dir: Path
    user_plugins_dir: Path
    news_poll_interval_seconds: int
    quote_poll_interval_seconds: int
    macro_check_interval_seconds: int
    queue_poll_interval_seconds: float
    worker_enabled: bool
    sec_user_agent: str
    default_host: str = "127.0.0.1"
    default_port: int = 8765


def load_settings(
    *,
    db_path: Path | None = None,
    worker_enabled: bool | None = None,
) -> Settings:
    repo_root = _default_repo_root()
    env_home = os.getenv("WOMBAT_WATCHER_HOME", "").strip()
    data_dir = Path(env_home).expanduser().resolve() if env_home else (repo_root / "data")
    data_dir.mkdir(parents=True, exist_ok=True)

    resolved_db = db_path if db_path is not None else (data_dir / "wombat_watcher.db")
    resolved_db.parent.mkdir(parents=True, exist_ok=True)

    builtin_plugins_dir = repo_root / "plugins"
    user_plugins_dir = data_dir / "plugins"
    (user_plugins_dir / "strategies").mkdir(parents=True, exist_ok=True)
    (user_plugins_dir / "quotes").mkdir(parents=True, exist_ok=True)

    env_worker = os.getenv("WOMBAT_WATCHER_WORKER", "1").strip().lower() not in {"0", "false", "no"}

    return Settings(
        repo_root=repo_root,
        data_dir=data_dir,
        db_path=resolved_db,
        builtin_plugins_dir=builtin_plugins_dir,
        user_plugins_dir=user_plugins_dir,
        news_poll_interval_seconds=int(os.getenv("WOMBAT_NEWS_POLL_SECONDS", "180")),
        quote_poll_interval_seconds=int(os.getenv("WOMBAT_QUOTE_POLL_SECONDS", "60")),
        macro_check_interval_seconds=int(os.getenv("WOMBAT_MACRO_CHECK_SECONDS", "120")),
        queue_poll_interval_seconds=float(os.getenv("WOMBAT_QUEUE_POLL_SECONDS", "1.5")),
        worker_enabled=env_worker if worker_enabled is None else worker_enabled,
        sec_user_agent=os.getenv(
            "WOMBAT_SEC_USER_AGENT",
            "WombatWatcher/0.1 (local-research-sentinel; contact: user@example.com)",
        ),
        default_host=os.getenv("WOMBAT_WATCHER_HOST", "127.0.0.1"),
        default_port=int(os.getenv("WOMBAT_WATCHER_PORT", "8765")),
    )

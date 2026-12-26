from __future__ import annotations

import argparse
import asyncio
import json

import uvicorn

from app.config import load_settings
from app.runtime import create_runtime


def main() -> None:
    parser = argparse.ArgumentParser(description="Wombat Watcher headless sentinel CLI (read-only, no trading)")
    parser.add_argument("command", choices=["status", "scan", "drain", "serve"], help="Action to run")
    parser.add_argument("--host", default=None)
    parser.add_argument("--port", type=int, default=None)
    args = parser.parse_args()

    settings = load_settings(worker_enabled=(args.command == "serve"))
    if args.command == "serve":
        uvicorn.run(
            "app.main:app",
            host=args.host or settings.default_host,
            port=args.port or settings.default_port,
            reload=False,
        )
        return

    rt = create_runtime(settings)
    try:
        if args.command == "status":
            info = {
                "db_path": str(rt.settings.db_path),
                "journal_mode": rt.store.get_journal_mode(),
                "tickers": [f"{t.symbol} ({t.status})" for t in rt.store.list_tickers()],
                "strategies": [s.id for s in rt.strategies.list()],
                "queue": rt.store.queue_stats(),
                "provider_mode": rt.providers.mode_label(),
                "trading_enabled": False,
            }
            print(json.dumps(info, ensure_ascii=False, indent=2))
        elif args.command == "scan":
            res = asyncio.run(rt.sentinel.scan_sources(drain_immediately=True))
            print(json.dumps(res, ensure_ascii=False, indent=2))
        elif args.command == "drain":
            done = asyncio.run(rt.sentinel.drain_queue(limit=50))
            print(json.dumps({"processed": done, "queue": rt.store.queue_stats()}, ensure_ascii=False, indent=2))
    finally:
        rt.store.close()


if __name__ == "__main__":
    main()

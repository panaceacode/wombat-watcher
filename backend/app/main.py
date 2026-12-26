from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import Settings
from app.routers import chat, journal, macro, plugins, signals, watchlist
from app.runtime import AppRuntime, create_runtime


def create_app(settings: Settings | None = None) -> FastAPI:
    runtime: AppRuntime = create_runtime(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.runtime = runtime
        await runtime.sentinel.start()
        try:
            yield
        finally:
            await runtime.sentinel.stop()
            runtime.langfuse.shutdown()
            runtime.store.close()

    app = FastAPI(
        title="Wombat Watcher API",
        version="0.1.0",
        description="Stock market sentinel and AI research backend.",
        lifespan=lifespan,
    )
    app.state.runtime = runtime

    allowed_origins = list(
        dict.fromkeys(
            [
                "http://localhost:5173",
                "http://127.0.0.1:5173",
                "http://localhost:8765",
                "http://127.0.0.1:8765",
                f"http://localhost:{runtime.settings.default_port}",
                f"http://127.0.0.1:{runtime.settings.default_port}",
                "null",
            ]
        )
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=allowed_origins,
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.get("/healthz")
    def healthz() -> dict[str, Any]:
        rt: AppRuntime = app.state.runtime
        return {
            "status": "ok",
            "version": "0.1.0",
            "journal_mode": rt.store.get_journal_mode(),
            "worker_running": rt.sentinel.is_running,
            "queue": rt.store.queue_stats(),
            "strategies_count": len(rt.strategies.list()),
            "tickers_count": len(rt.store.list_tickers()),
            "provider_mode": rt.providers.mode_label(),
            "last_scan_at": rt.sentinel.last_scan_at,
            "last_quote_refresh_at": rt.sentinel.last_quote_refresh_at,
            "quote_status": rt.sentinel.get_quote_status(),
            "trading_enabled": False,
        }

    app.include_router(watchlist.router)
    app.include_router(signals.router)
    app.include_router(macro.router)
    app.include_router(journal.router)
    app.include_router(chat.router)
    app.include_router(plugins.router)
    return app


class _LazyApp:
    """Defer create_app() until first ASGI call so importing app.main has no DB side effects."""

    def __init__(self) -> None:
        self._app: FastAPI | None = None

    def _get(self) -> FastAPI:
        if self._app is None:
            self._app = create_app()
        return self._app

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        await self._get()(scope, receive, send)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._get(), name)


app = _LazyApp()

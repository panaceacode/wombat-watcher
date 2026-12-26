from __future__ import annotations

from dataclasses import dataclass

from app.config import Settings, load_settings
from app.harness.sentinel import SentinelEngine
from app.plugins.langfuse_tracer import LangfuseTracer
from app.plugins.mcp_client import MCPRegistry
from app.plugins.notifiers import NotifierRegistry
from app.plugins.providers import ModelRouter
from app.plugins.quotes import QuoteRegistry
from app.plugins.sources import SourceRegistry
from app.plugins.strategies import StrategyRegistry
from app.storage.seed import seed_if_empty
from app.storage.sqlite_store import SQLiteStore


@dataclass
class AppRuntime:
    settings: Settings
    store: SQLiteStore
    strategies: StrategyRegistry
    providers: ModelRouter
    sources: SourceRegistry
    quotes: QuoteRegistry
    notifiers: NotifierRegistry
    mcp: MCPRegistry
    langfuse: LangfuseTracer
    sentinel: SentinelEngine


def create_runtime(settings: Settings | None = None) -> AppRuntime:
    cfg = settings or load_settings()
    store = SQLiteStore(cfg.db_path)
    seed_if_empty(store)
    strategies = StrategyRegistry(store, cfg.builtin_plugins_dir, cfg.user_plugins_dir)
    langfuse = LangfuseTracer(store)
    providers = ModelRouter(store, langfuse=langfuse)
    sources = SourceRegistry(store, cfg)
    quotes = QuoteRegistry(store, cfg.user_plugins_dir)
    notifiers = NotifierRegistry(store)
    mcp = MCPRegistry(store)
    sentinel = SentinelEngine(
        settings=cfg,
        store=store,
        strategies=strategies,
        providers=providers,
        sources=sources,
        quotes=quotes,
        notifiers=notifiers,
        mcp=mcp,
        langfuse=langfuse,
    )
    return AppRuntime(
        settings=cfg,
        store=store,
        strategies=strategies,
        providers=providers,
        sources=sources,
        quotes=quotes,
        notifiers=notifiers,
        mcp=mcp,
        langfuse=langfuse,
        sentinel=sentinel,
    )

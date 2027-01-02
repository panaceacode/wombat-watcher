from __future__ import annotations

import asyncio
import hashlib
import logging
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from typing import Any

from app.config import Settings
from app.harness.context_builder import ContextBuilder
from app.harness.chat_tools import ChatToolbox
from app.harness.financial_math import compute_position_stats
from app.harness.models import (
    AlertPayload,
    AnalysisFact,
    BehaviorInsight,
    ChatMessage,
    PriceTrigger,
    QueueItem,
    RawEvent,
    Signal,
    ThoughtNote,
    utc_now_iso,
)
from app.harness.trajectory import TrajectoryRecorder
from app.plugins.mcp_client import MCPRegistry
from app.plugins.notifiers import NotifierRegistry
from app.plugins.providers import ModelRouter
from app.plugins.quotes import QuoteRegistry, QuoteTick, us_equity_market_state
from app.plugins.sources import SourceRegistry, is_duplicate_event
from app.plugins.strategies import StrategyRegistry
from app.storage.base import Storage

logger = logging.getLogger(__name__)


def _parse_iso(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _format_direction_label(direction: str, locale: str) -> str:
    norm = (direction or "neutral").strip().lower()
    if str(locale or "en").lower().startswith("zh"):
        return {
            "bullish": "利好",
            "bearish": "利空",
            "mixed": "多空交织",
            "neutral": "中性",
        }.get(norm, "中性")
    return {
        "bullish": "Bullish",
        "bearish": "Bearish",
        "mixed": "Mixed",
        "neutral": "Neutral",
    }.get(norm, "Neutral")


class SentinelEngine:
    """Event-driven market sentinel harness with durable SQLite queue & background worker."""

    def __init__(
        self,
        *,
        settings: Settings,
        store: Storage,
        strategies: StrategyRegistry,
        providers: ModelRouter,
        sources: SourceRegistry,
        quotes: QuoteRegistry | None = None,
        notifiers: NotifierRegistry,
        mcp: MCPRegistry | None = None,
        langfuse: Any | None = None,
    ) -> None:
        self.settings = settings
        self.store = store
        self.strategies = strategies
        self.providers = providers
        self.sources = sources
        self.quotes = quotes or QuoteRegistry(store, settings.user_plugins_dir)
        self.notifiers = notifiers
        self.mcp = mcp or MCPRegistry(store)
        self.langfuse = langfuse
        self.chat_tools = ChatToolbox(store, strategies)
        self._pending_mcp_approvals: dict[str, dict[str, Any]] = {}
        self.trajectory = TrajectoryRecorder(store)
        self.context_builder = ContextBuilder(store, strategies, providers)
        self._worker_task: asyncio.Task | None = None
        self._scheduler_task: asyncio.Task | None = None
        self._quote_stream_task: asyncio.Task | None = None
        self._macro_boot_task: asyncio.Task | None = None
        self._quote_stop_event: asyncio.Event | None = None
        self._quote_subscribers: set[asyncio.Queue[dict[str, Any]]] = set()
        self._running = False
        self.last_scan_at: str | None = None
        self.last_quote_refresh_at: str | None = None
        self._last_macro_sync_at: str | None = None
        active_prov, _ = self.quotes.get_active()
        self._quote_status: dict[str, Any] = {
            "provider_id": active_prov.provider_id,
            "provider_name": active_prov.name,
            "supports_streaming": active_prov.supports_streaming,
            "connected": False,
            "market_state": us_equity_market_state(),
            "last_tick_at": None,
            "error": None,
        }

    @property
    def is_running(self) -> bool:
        return self._running

    def get_quote_status(self) -> dict[str, Any]:
        active_prov, _ = self.quotes.get_active()
        st = dict(self._quote_status)
        if st.get("provider_id") != active_prov.provider_id:
            st["provider_id"] = active_prov.provider_id
            st["provider_name"] = active_prov.name
            st["supports_streaming"] = active_prov.supports_streaming
        if not st.get("market_state") or st.get("market_state") == "UNKNOWN":
            st["market_state"] = us_equity_market_state()
        return st

    def subscribe_quotes(self) -> asyncio.Queue[dict[str, Any]]:
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=200)
        self._quote_subscribers.add(q)
        return q

    def unsubscribe_quotes(self, q: asyncio.Queue[dict[str, Any]]) -> None:
        self._quote_subscribers.discard(q)

    def _broadcast_quote_event(self, event_type: str, data: dict[str, Any]) -> None:
        msg = {"event": event_type, "data": data}
        for q in list(self._quote_subscribers):
            if q.full():
                try:
                    q.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            try:
                q.put_nowait(msg)
            except asyncio.QueueFull:
                pass

    def restart_quote_stream(self) -> None:
        """Signal the background quote loop to reload active provider/config/symbols immediately."""
        active_prov, _ = self.quotes.get_active()
        self._quote_status.update(
            {
                "provider_id": active_prov.provider_id,
                "provider_name": active_prov.name,
                "supports_streaming": active_prov.supports_streaming,
                "connected": False,
                "error": None,
            }
        )
        self._broadcast_quote_event("status", self.get_quote_status())
        if self._quote_stop_event is not None:
            self._quote_stop_event.set()

    async def start(self) -> None:
        if self._running or not self.settings.worker_enabled:
            return
        recovered = self.store.requeue_stale_processing_jobs()
        if recovered:
            logger.warning("Recovered %d stale processing job(s) on startup", recovered)
        self._running = True
        self._worker_task = asyncio.create_task(self._worker_loop())
        self._scheduler_task = asyncio.create_task(self._scheduler_loop())
        self._quote_stream_task = asyncio.create_task(self._quote_stream_loop())
        self._macro_boot_task = asyncio.create_task(self._safe_initial_macro_sync())

    async def _safe_initial_macro_sync(self) -> None:
        try:
            await self.sync_fred_macro()
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            logger.warning("Initial macro sync failed: %s", exc)

    async def stop(self) -> None:
        self._running = False
        if self._quote_stop_event is not None:
            self._quote_stop_event.set()
        for task in (self._worker_task, self._scheduler_task, self._quote_stream_task, self._macro_boot_task):
            if task:
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
        self._worker_task = None
        self._scheduler_task = None
        self._quote_stream_task = None
        self._macro_boot_task = None
        self._quote_stop_event = None

    async def _worker_loop(self) -> None:
        while self._running:
            try:
                processed = await self.process_next_job()
                if not processed:
                    await asyncio.sleep(self.settings.queue_poll_interval_seconds)
            except asyncio.CancelledError:
                break
            except Exception:
                logger.exception("Unhandled error in sentinel worker loop")
                await asyncio.sleep(2.0)

    async def _scheduler_loop(self) -> None:
        last_news = 0.0
        last_quotes = 0.0
        last_macro = 0.0
        last_news_prune = -86400.0
        last_macro_sync = asyncio.get_running_loop().time()
        loop = asyncio.get_running_loop()
        while self._running:
            now = loop.time()
            try:
                if self._quote_stream_task is None and now - last_quotes >= self.settings.quote_poll_interval_seconds:
                    last_quotes = now
                    await self.refresh_quotes_and_check_triggers()
                if now - last_news >= self.settings.news_poll_interval_seconds:
                    last_news = now
                    await self.scan_sources(drain_immediately=False)
                if now - last_macro >= self.settings.macro_check_interval_seconds:
                    last_macro = now
                    await self.check_due_macro_releases()
                if now - last_macro_sync >= 3600.0:
                    last_macro_sync = now
                    await self.sync_fred_macro()
                if now - last_news_prune >= 86400.0:
                    last_news_prune = now
                    prune_res = self.store.prune_old_low_impact_news(max_age_days=30, max_impact=5)
                    if prune_res["deleted_signals"] > 0 or prune_res["deleted_events"] > 0:
                        self.trajectory.record(
                            run_id=f"prune-{uuid.uuid4().hex[:8]}",
                            stage="maintenance.prune_news",
                            summary=(
                                f"Pruned {prune_res['deleted_signals']} old low-impact signals "
                                f"and {prune_res['deleted_events']} orphan raw events"
                            ),
                            payload=prune_res,
                        )
            except asyncio.CancelledError:
                break
            except Exception:
                logger.exception("Unhandled error in sentinel scheduler loop")
            if self._running:
                await asyncio.sleep(15.0)

    async def _quote_stream_loop(self) -> None:
        backoff = 5.0
        while self._running:
            stop_ev = asyncio.Event()
            self._quote_stop_event = stop_ev
            provider, cfg = self.quotes.get_active()
            symbols = [t.symbol for t in self.store.list_tickers()]
            self._quote_status.update(
                {
                    "provider_id": provider.provider_id,
                    "provider_name": provider.name,
                    "supports_streaming": provider.supports_streaming,
                    "market_state": us_equity_market_state(),
                    "error": None,
                }
            )
            self._broadcast_quote_event("status", self.get_quote_status())
            if not symbols:
                try:
                    await asyncio.wait_for(stop_ev.wait(), timeout=10.0)
                except asyncio.TimeoutError:
                    pass
                continue
            try:
                await provider.stream_quotes(symbols, cfg, self._on_live_quote_tick, stop_ev)
                backoff = 5.0
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.warning("Quote stream (%s) error: %s", provider.provider_id, exc)
                self._quote_status.update(
                    {
                        "connected": False,
                        "error": str(exc),
                        "market_state": us_equity_market_state(),
                    }
                )
                self._broadcast_quote_event("status", self.get_quote_status())
                if self._running and not stop_ev.is_set():
                    try:
                        await asyncio.wait_for(stop_ev.wait(), timeout=backoff)
                    except asyncio.TimeoutError:
                        pass
                    backoff = min(backoff * 1.5, 20.0)

    async def _on_live_quote_tick(self, tick: QuoteTick) -> None:
        self._apply_quote_tick(tick)

    def _apply_quote_tick(self, tick: QuoteTick) -> tuple[bool, int]:
        profile = self.store.get_ticker(tick.symbol)
        if not profile:
            return False, 0
        profile.last_price = tick.price
        if tick.prev_close is not None:
            profile.prev_close = tick.prev_close
        profile.intraday_change_pct = tick.intraday_change_pct
        profile.price_updated_at = tick.updated_at
        self.store.upsert_ticker(profile)
        fired = self.evaluate_triggers_for_symbol(profile.symbol)
        self.last_quote_refresh_at = tick.updated_at

        was_connected = bool(self._quote_status.get("connected"))
        prev_state = self._quote_status.get("market_state")
        self._quote_status.update(
            {
                "connected": True,
                "market_state": tick.market_state or us_equity_market_state(),
                "last_tick_at": tick.updated_at,
                "error": None,
            }
        )
        if not was_connected or prev_state != self._quote_status["market_state"]:
            self._broadcast_quote_event("status", self.get_quote_status())

        stats = compute_position_stats(
            profile.cost_basis,
            profile.shares,
            profile.last_price,
            realized_pnl=profile.realized_pnl,
        )
        strategy = self.strategies.get(profile.default_strategy_id)
        val = self.context_builder.compute_valuation(profile.symbol, strategy)
        self._broadcast_quote_event(
            "quote",
            {
                "symbol": profile.symbol,
                "price": tick.price,
                "prev_close": profile.prev_close,
                "intraday_change_pct": tick.intraday_change_pct,
                "market_state": tick.market_state,
                "source": tick.source,
                "updated_at": tick.updated_at,
                "position_stats": stats,
                "valuation": val.model_dump() if val else None,
            },
        )
        return True, fired

    def _broadcast_signal_event(self, sig: Signal, ev: RawEvent) -> None:
        payload = sig.model_dump()
        payload.update(
            {
                "event_title": ev.title,
                "event_type": ev.event_type,
                "source_id": ev.source_id,
                "event_url": ev.url,
            }
        )
        self._broadcast_quote_event("signal", payload)

    # ---------------- Producers ----------------

    async def scan_sources(self, *, drain_immediately: bool = False) -> dict[str, Any]:
        run_id = self.trajectory.new_run_id("scan")
        rss_events, rss_warn = await self.sources.fetch_rss_events()
        sec_events, sec_warn = await self.sources.fetch_sec_edgar_events()
        fh_events, fh_metrics, fh_warn = await self.sources.fetch_finnhub_news_and_metrics()

        metrics_updated = 0
        for sym, m_dict in fh_metrics.items():
            profile = self.store.get_ticker(sym)
            if profile and m_dict:
                merged = dict(profile.metrics)
                merged.update(m_dict)
                profile.metrics = merged
                self.store.upsert_ticker(profile)
                metrics_updated += 1
                strategy = self.strategies.get(profile.default_strategy_id)
                val = self.context_builder.compute_valuation(profile.symbol, strategy)
                if profile.last_price is not None:
                    stats = compute_position_stats(
                        profile.cost_basis,
                        profile.shares,
                        profile.last_price,
                        realized_pnl=profile.realized_pnl,
                    )
                    self._broadcast_quote_event(
                        "quote",
                        {
                            "symbol": profile.symbol,
                            "price": profile.last_price,
                            "prev_close": profile.prev_close,
                            "intraday_change_pct": profile.intraday_change_pct or 0.0,
                            "market_state": self._quote_status.get("market_state") or us_equity_market_state(),
                            "source": "finnhub_metrics",
                            "updated_at": profile.price_updated_at or utc_now_iso(),
                            "position_stats": stats,
                            "valuation": val.model_dump() if val else None,
                            "metrics": dict(profile.metrics),
                        },
                    )

        seen_events: list[RawEvent] = list(self.store.list_raw_events(limit=300))
        inserted = 0
        deduped = 0
        queued = 0
        for ev in [*rss_events, *sec_events, *fh_events]:
            if not ev.symbols:
                continue
            if is_duplicate_event(ev, seen_events) is not None:
                deduped += 1
                continue
            saved, created = self.store.insert_raw_event(ev)
            if not created:
                deduped += 1
                continue
            seen_events.append(saved)
            inserted += 1
            for sym in saved.symbols:
                profile = self.store.get_ticker(sym)
                if profile is not None and not profile.news_enabled:
                    continue
                _, enq = self.store.enqueue_job(
                    "ingest_event",
                    {"event_id": saved.event_id, "symbol": sym},
                    idempotency_key=f"ingest:{saved.event_id}:{sym}",
                    priority=60 if saved.event_type in {"filing", "macro"} else 40,
                )
                if enq:
                    queued += 1

        self.last_scan_at = utc_now_iso()
        warnings = [*rss_warn, *sec_warn, *fh_warn]
        self.trajectory.record(
            run_id,
            "source_scan",
            f"Scan complete: {inserted} new events, {deduped} deduped, {queued} queued jobs, {metrics_updated} fundamentals refreshed",
            payload={
                "inserted": inserted,
                "deduped": deduped,
                "queued": queued,
                "metrics_updated": metrics_updated,
                "warnings": warnings,
            },
        )
        drained = 0
        if drain_immediately and queued > 0:
            drained = await self.drain_queue(limit=max(queued * 3, 20))
        return {
            "inserted_events": inserted,
            "deduped_events": deduped,
            "queued_jobs": queued,
            "drained_jobs": drained,
            "metrics_updated": metrics_updated,
            "warnings": warnings,
            "last_scan_at": self.last_scan_at,
        }

    async def sync_fred_macro(self) -> dict[str, Any]:
        """Auto-sync investor-readable FRED macro series and upcoming public economic calendar."""
        run_id = self.trajectory.new_run_id("fred")
        updated = 0
        warnings: list[str] = []
        subs_by_id = {s.macro_id: s for s in self.store.list_macro_subscriptions()}
        fred_subs = [s for s in subs_by_id.values() if s.fred_series]

        sem = asyncio.Semaphore(6)

        async def _fetch_one(sub: Any) -> tuple[Any, str | None, str | None]:
            async with sem:
                try:
                    latest, prev, _obs_date = await self.sources.fetch_fred_transformed(
                        sub.macro_id, sub.fred_series
                    )
                    return sub, latest, prev
                except Exception:
                    return sub, None, None

        fred_task = asyncio.gather(*(_fetch_one(s) for s in fred_subs))
        cal_task = self.sources.fetch_economic_calendar()
        fred_results, cal_outcome = await asyncio.gather(fred_task, cal_task, return_exceptions=True)

        if isinstance(fred_results, Exception):
            warnings.append(f"FRED sync error: {fred_results}")
            fred_results = []
        for sub, latest, prev in fred_results:
            if latest is None:
                warnings.append(f"FRED {sub.fred_series}: unavailable")
                continue
            old_actual = (sub.actual_value or "").strip()
            sub.actual_value = latest
            if prev is not None:
                sub.previous_value = prev
            self.store.upsert_macro_subscription(sub)
            updated += 1
            if (
                sub.enabled
                and old_actual
                and latest != old_actual
                and self.providers.is_reasoning_configured()
            ):
                self.enqueue_macro_trigger(sub.macro_id, actual_value=latest)

        if isinstance(cal_outcome, Exception):
            cal_events: list[dict[str, Any]] = []
            cal_warn = [f"Calendar sync error: {cal_outcome}"]
        else:
            cal_events, cal_warn = cal_outcome
        warnings.extend(cal_warn)
        cutoff_iso = (datetime.now(timezone.utc) - timedelta(minutes=15)).isoformat()
        upcoming_cal = [
            ev
            for ev in cal_events
            if not ev.get("release_at") or str(ev["release_at"]) >= cutoff_iso
        ]
        if upcoming_cal or not cal_warn:
            self.store.set_setting("macro.upcoming_calendar", upcoming_cal[:30])
        seen_next: set[str] = set()
        for ev in upcoming_cal:
            mid = ev.get("macro_id")
            if not mid or mid not in subs_by_id or mid in seen_next:
                continue
            rel_at = str(ev.get("release_at") or "")
            if rel_at and rel_at < cutoff_iso:
                continue
            seen_next.add(mid)
            sub = subs_by_id[mid]
            if rel_at:
                sub.next_release_at = rel_at
            if ev.get("forecast"):
                sub.consensus_value = str(ev["forecast"])
            if not sub.previous_value and ev.get("previous"):
                sub.previous_value = str(ev["previous"])
            self.store.upsert_macro_subscription(sub)
        if not cal_warn:
            for mid, sub in subs_by_id.items():
                if mid not in seen_next and sub.next_release_at and sub.next_release_at < cutoff_iso:
                    sub.next_release_at = None
                    self.store.upsert_macro_subscription(sub)

        synced_at = utc_now_iso()
        self._last_macro_sync_at = synced_at
        self.trajectory.record(
            run_id,
            "fred_sync",
            f"Macro sync complete: updated {updated} FRED series, {len(cal_events)} calendar releases",
            payload={"updated": updated, "calendar_events": len(cal_events), "warnings": warnings},
        )
        return {
            "updated": updated,
            "calendar_events": len(cal_events),
            "warnings": warnings,
            "synced_at": synced_at,
        }

    sync_macro_data = sync_fred_macro

    async def refresh_quotes_and_check_triggers(self) -> dict[str, Any]:
        provider, cfg = self.quotes.get_active()
        symbols = [t.symbol for t in self.store.list_tickers()]
        ticks, warnings = await provider.fetch_quotes(symbols, cfg)
        updated = 0
        triggered = 0
        for tick in ticks.values():
            ok, fired = self._apply_quote_tick(tick)
            if ok:
                updated += 1
                triggered += fired
        if not ticks and warnings:
            self._quote_status.update({"connected": False, "error": warnings[0]})
            self._broadcast_quote_event("status", self.get_quote_status())
        now_iso = self.last_quote_refresh_at or utc_now_iso()
        return {
            "provider_id": provider.provider_id,
            "updated": updated,
            "triggered": triggered,
            "warnings": warnings,
            "updated_at": now_iso,
        }

    def evaluate_triggers_for_symbol(self, symbol: str) -> int:
        sym = symbol.upper().strip()
        profile = self.store.get_ticker(sym)
        if not profile or profile.last_price is None:
            return 0
        now_dt = datetime.now(timezone.utc)
        fired = 0
        for trg in self.store.list_triggers(sym):
            if not trg.enabled:
                continue
            last_dt = _parse_iso(trg.last_triggered_at)
            if last_dt is not None:
                elapsed_min = (now_dt - last_dt).total_seconds() / 60.0
                if elapsed_min < trg.cooldown_minutes:
                    continue

            strategy = self.strategies.get(trg.strategy_id or profile.default_strategy_id)
            hit = False
            reason = ""
            if trg.rule_type == "pct_change_abs":
                chg = abs(float(profile.intraday_change_pct or 0.0))
                if chg >= trg.threshold:
                    hit = True
                    reason = f"日内涨跌幅 {profile.intraday_change_pct:+.2f}% 突破阈值 ±{trg.threshold:.2f}%"
            elif trg.rule_type == "price_above":
                if profile.last_price >= trg.threshold:
                    hit = True
                    reason = f"现价 ${profile.last_price:.2f} 突破目标上沿 ${trg.threshold:.2f}"
            elif trg.rule_type == "price_below":
                if profile.last_price <= trg.threshold:
                    hit = True
                    reason = f"现价 ${profile.last_price:.2f} 跌破关注价位 ${trg.threshold:.2f}"
            elif trg.rule_type == "cost_deviation_pct" and profile.cost_basis and profile.cost_basis > 0:
                stats = compute_position_stats(profile.cost_basis, profile.shares or 1.0, profile.last_price)
                ret = stats.get("return_pct")
                if ret is not None and abs(ret) >= trg.threshold:
                    hit = True
                    reason = f"相对成本 ${profile.cost_basis:.2f} 偏离 {ret:+.2f}% (阈值 ±{trg.threshold:.2f}%)"
            elif trg.rule_type == "valuation_mos_gte":
                val = self.context_builder.compute_valuation(sym, strategy)
                if val and val.margin_of_safety_pct is not None and val.margin_of_safety_pct >= trg.threshold:
                    hit = True
                    reason = (
                        f"进入自定义估值击球区：「{strategy.valuation.label}」公允价 ${val.fair_value:.2f}，"
                        f"安全边际 {val.margin_of_safety_pct:.2f}% >= {trg.threshold:.2f}%"
                    )

            if hit:
                trg.last_triggered_at = now_dt.replace(microsecond=0).isoformat()
                self.store.upsert_trigger(trg)
                bucket = now_dt.strftime("%Y%m%d%H%M")
                idem = f"ptrig:{trg.trigger_id}:{bucket}"
                self.store.enqueue_job(
                    "price_trigger",
                    {
                        "trigger_id": trg.trigger_id,
                        "symbol": sym,
                        "strategy_id": strategy.id,
                        "price": profile.last_price,
                        "reason": reason,
                        "rule_type": trg.rule_type,
                        "idempotency_key": idem,
                    },
                    idempotency_key=idem,
                    priority=90,
                )
                fired += 1
        return fired

    async def check_due_macro_releases(self) -> int:
        now_dt = datetime.now(timezone.utc)
        enqueued = 0
        for sub in self.store.list_macro_subscriptions():
            if not sub.enabled or not sub.next_release_at:
                continue
            rel_dt = _parse_iso(sub.next_release_at)
            if rel_dt is not None and rel_dt <= now_dt:
                idem = f"macro:{sub.macro_id}:{rel_dt.strftime('%Y%m%d%H')}"
                _, created = self.store.enqueue_job(
                    "macro_release",
                    {
                        "macro_id": sub.macro_id,
                        "actual_value": sub.actual_value or "待官方披露",
                        "consensus_value": sub.consensus_value,
                        "previous_value": sub.previous_value,
                        "idempotency_key": idem,
                    },
                    idempotency_key=idem,
                    priority=95,
                )
                if created:
                    enqueued += 1
        return enqueued

    def enqueue_macro_trigger(self, macro_id: str, actual_value: str | None = None, consensus_value: str | None = None) -> QueueItem:
        sub = self.store.get_macro_subscription(macro_id)
        if not sub:
            raise KeyError(f"Macro subscription not found: {macro_id}")
        if actual_value is not None:
            sub.actual_value = actual_value
        if consensus_value is not None:
            sub.consensus_value = consensus_value
        self.store.upsert_macro_subscription(sub)
        digest = hashlib.sha1(f"{macro_id}:{utc_now_iso()}:{sub.actual_value}".encode()).hexdigest()[:10]
        idem = f"macro_manual:{macro_id}:{digest}"
        item, _ = self.store.enqueue_job(
            "macro_release",
            {
                "macro_id": macro_id,
                "actual_value": sub.actual_value or sub.consensus_value or "已公布",
                "consensus_value": sub.consensus_value,
                "previous_value": sub.previous_value,
                "manual": True,
                "idempotency_key": idem,
            },
            idempotency_key=idem,
            priority=98,
        )
        return item

    def enqueue_manual_analysis(self, event_id: str, symbol: str | None = None, strategy_id: str | None = None) -> QueueItem:
        ev = self.store.get_raw_event(event_id)
        if not ev:
            raise KeyError(f"Event not found: {event_id}")
        target_sym = (symbol or (ev.symbols[0] if ev.symbols else "NVDA")).upper().strip()
        profile = self.store.get_ticker(target_sym)
        sid = strategy_id or (profile.default_strategy_id if profile else "fundamental-core")
        nonce = uuid.uuid4().hex[:8]
        idem = f"manual:{event_id}:{target_sym}:{sid}:{nonce}"
        item, _ = self.store.enqueue_job(
            "deep_analyze",
            {
                "event_id": event_id,
                "symbol": target_sym,
                "strategy_id": sid,
                "manual": True,
                "idempotency_key": idem,
            },
            idempotency_key=idem,
            priority=100,
        )
        return item

    # ---------------- Consumer ----------------

    async def drain_queue(self, limit: int = 20) -> int:
        done = 0
        for _ in range(limit):
            ok = await self.process_next_job()
            if not ok:
                break
            done += 1
        return done

    async def process_next_job(self) -> bool:
        job = self.store.claim_next_job()
        if not job:
            return False
        run_id = self.trajectory.new_run_id(job.job_type[:6])
        try:
            if job.job_type == "ingest_event":
                await self._handle_ingest_event(run_id, job.payload)
            elif job.job_type == "deep_analyze":
                await self._handle_deep_analyze(run_id, job.payload, job_key=job.idempotency_key)
            elif job.job_type == "macro_release":
                await self._handle_macro_release(run_id, job.payload, job_key=job.idempotency_key)
            elif job.job_type == "price_trigger":
                await self._handle_price_trigger(run_id, job.payload, job_key=job.idempotency_key)
            else:
                raise ValueError(f"Unsupported job_type: {job.job_type}")
            self.store.complete_job(job.queue_id)
            return True
        except Exception as exc:
            if job.job_type == "deep_analyze" and job.payload.get("manual"):
                logger.exception("Manual deep_analyze failed for %s", job.payload.get("event_id"))
                self._broadcast_quote_event(
                    "analysis_status",
                    {
                        "status": "failed",
                        "event_id": str(job.payload.get("event_id") or ""),
                        "symbol": str(job.payload.get("symbol") or ""),
                        "strategy_id": str(job.payload.get("strategy_id") or ""),
                        "error": str(exc),
                    },
                )
            self.store.fail_job(job.queue_id, str(exc))
            self.trajectory.record(
                run_id,
                "job_failed",
                f"任务 {job.job_type} 执行失败: {exc}",
                payload={"queue_id": job.queue_id, "attempts": job.attempts},
            )
            return True

    async def _handle_ingest_event(self, run_id: str, payload: dict[str, Any]) -> None:
        ev = self.store.get_raw_event(str(payload["event_id"]))
        sym = str(payload["symbol"]).upper()
        profile = self.store.get_ticker(sym)
        if not ev or not profile:
            return

        prov_cfg = self.providers.get_config()
        auto_analyze = bool(prov_cfg.auto_analyze)
        auto_l2_score = bool(prov_cfg.auto_l2_score)
        strategy = self.strategies.get(profile.default_strategy_id)
        if not auto_analyze:
            sig_id = f"sig_{hashlib.sha1(f'raw:{ev.event_id}:{sym}:{strategy.id}'.encode('utf-8')).hexdigest()[:12]}"
            if auto_l2_score and self.providers.is_fast_configured():
                gate = await self.providers.gate_event(
                    symbol=sym,
                    title=ev.title,
                    summary=ev.summary,
                    event_type=ev.event_type,
                    kill_switch=profile.kill_switch,
                )
                prev_sig = self.store.get_signal(sig_id)
                already_pushed = bool(prev_sig.pushed) if prev_sig else False
                sig = Signal(
                    signal_id=sig_id,
                    event_id=ev.event_id,
                    symbol=sym,
                    strategy_id=strategy.id,
                    impact_score=int(gate["impact_score"]),
                    direction=gate["direction"],
                    horizon=gate["horizon"],
                    transmission_path=f"{ev.event_type.upper()} -> {sym}",
                    thesis_collision=bool(gate["thesis_collision"]),
                    summary=gate["summary"],
                    analysis_md="AI analysis is manual-only. Click AI Analyze on this card to run deep analysis.",
                    pushed=already_pushed,
                )
                saved_sig = self.store.upsert_signal(sig)
                event_kind = "macro" if ev.event_type == "macro" else "signal"
                should_push = (
                    not already_pushed
                    and (
                        saved_sig.impact_score >= strategy.push_min_impact
                        or saved_sig.thesis_collision
                        or ev.event_type == "macro"
                    )
                )
                if should_push:
                    dir_label = _format_direction_label(
                        saved_sig.direction, self.providers.get_ui_locale()
                    )
                    alert = AlertPayload(
                        alert_id=f"alt_{uuid.uuid4().hex[:10]}",
                        severity=(
                            "critical"
                            if saved_sig.thesis_collision
                            else ("warning" if saved_sig.impact_score >= 8 else "info")
                        ),
                        title=f"[{sym}] {saved_sig.impact_score}/10 · {dir_label} · {ev.title[:42]}",
                        body=saved_sig.summary,
                        symbol=sym,
                        impact_score=saved_sig.impact_score,
                        strategy_id=strategy.id,
                        signal_id=saved_sig.signal_id,
                        url=ev.url or None,
                        thesis_collision=saved_sig.thesis_collision,
                    )
                    res = await self.notifiers.dispatch(alert, event_kind=event_kind)
                    if any(r.get("ok") for r in res):
                        saved_sig.pushed = True
                        saved_sig = self.store.upsert_signal(saved_sig)

                self._broadcast_signal_event(saved_sig, ev)
                self.trajectory.record(
                    run_id,
                    "l2_fast_score",
                    f"[{sym}] {ev.title[:50]} → fast_model 评分 {saved_sig.impact_score}/10 (仅 L2 打分，L3 保持手动)",
                    symbol=sym,
                    payload=gate,
                )
                return

            # Strict manual-only AI default: score locally with deterministic rules, zero LLM calls
            gate = self.providers._heuristic_gate(title=ev.title, summary=ev.summary, event_type=ev.event_type)
            sig = Signal(
                signal_id=sig_id,
                event_id=ev.event_id,
                symbol=sym,
                strategy_id=strategy.id,
                impact_score=int(gate["impact_score"]),
                direction=gate["direction"],
                horizon=gate["horizon"],
                transmission_path=f"{ev.event_type.upper()} -> {sym}",
                thesis_collision=bool(gate["thesis_collision"]),
                summary=gate["summary"],
                analysis_md="AI analysis is manual-only. Click AI Analyze on this card to run deep analysis.",
                pushed=False,
            )
            saved_sig = self.store.upsert_signal(sig)
            self._broadcast_signal_event(saved_sig, ev)
            self.trajectory.record(
                run_id,
                "l2_local_gate",
                f"[{sym}] {ev.title[:50]} → 规则评分 {gate['impact_score']}/10 (仅手动触发 AI 分析)",
                symbol=sym,
                payload=gate,
            )
            return

        gate = await self.providers.gate_event(
            symbol=sym,
            title=ev.title,
            summary=ev.summary,
            event_type=ev.event_type,
            kill_switch=profile.kill_switch,
        )
        auto_promote = self.providers.get_config().auto_promote_impact
        promote = (
            int(gate["impact_score"]) >= auto_promote
            or bool(gate["thesis_collision"])
            or ev.event_type in {"macro", "filing"}
        )

        self.trajectory.record(
            run_id,
            "l2_noise_gate",
            f"[{sym}] {ev.title[:50]} → 影响分 {gate['impact_score']}/10 | 晋升深度分析={promote}",
            symbol=sym,
            payload=gate,
        )

        if promote and self.providers.is_reasoning_configured():
            self.store.enqueue_job(
                "deep_analyze",
                {
                    "event_id": ev.event_id,
                    "symbol": sym,
                    "strategy_id": strategy.id,
                    "gate": gate,
                    "manual": False,
                },
                idempotency_key=f"deep:{ev.event_id}:{sym}:{strategy.id}",
                priority=80,
            )
        elif promote:
            sig = Signal(
                signal_id=f"sig_{hashlib.sha1(f'raw:{ev.event_id}:{sym}:{strategy.id}'.encode('utf-8')).hexdigest()[:12]}",
                event_id=ev.event_id,
                symbol=sym,
                strategy_id=strategy.id,
                impact_score=int(gate["impact_score"]),
                direction=gate["direction"],
                horizon=gate["horizon"],
                transmission_path=f"{ev.event_type.upper()} -> {sym}",
                thesis_collision=bool(gate["thesis_collision"]),
                summary=gate["summary"],
                analysis_md=(
                    "Reasoning model is not configured yet. "
                    "Configure Base URL, Model, and API Key in Plugins & Settings -> Model Router, then click AI Re-run."
                ),
                pushed=False,
            )
            saved_sig = self.store.upsert_signal(sig)
            self._broadcast_signal_event(saved_sig, ev)
        else:
            # Archive low-score event as folded signal
            sig = Signal(
                signal_id=f"sig_{uuid.uuid4().hex[:12]}",
                event_id=ev.event_id,
                symbol=sym,
                strategy_id=strategy.id,
                impact_score=int(gate["impact_score"]),
                direction=gate["direction"],
                horizon=gate["horizon"],
                transmission_path="Folded by L2 noise gate",
                thesis_collision=False,
                summary=gate["summary"],
                analysis_md="Impact score is below deep-analysis threshold; click AI Re-run to analyze manually.",
                pushed=False,
            )
            saved_sig = self.store.upsert_signal(sig)
            self._broadcast_signal_event(saved_sig, ev)

    async def _handle_deep_analyze(
        self, run_id: str, payload: dict[str, Any], *, job_key: str | None = None
    ) -> Signal | None:
        ev = self.store.get_raw_event(str(payload["event_id"]))
        sym = str(payload["symbol"]).upper()
        profile = self.store.get_ticker(sym)
        if not ev or not profile:
            return None

        strategy = self.strategies.get(str(payload.get("strategy_id") or profile.default_strategy_id))
        gate = payload.get("gate") or await self.providers.gate_event(
            symbol=sym,
            title=ev.title,
            summary=ev.summary,
            event_type=ev.event_type,
            kill_switch=profile.kill_switch,
        )

        context_text, valuation = await self.context_builder.build(
            sym,
            f"{ev.title} {ev.summary}",
            strategy,
        )
        result = await self.providers.deep_analyze(
            symbol=sym,
            event_title=ev.title,
            event_type=ev.event_type,
            context_text=context_text,
            strategy=strategy,
            valuation=valuation,
            fallback_gate=gate,
        )

        sig_seed = str(job_key or payload.get("idempotency_key") or f"{ev.event_id}:{sym}:{strategy.id}")
        sig_id = f"sig_{hashlib.sha1(sig_seed.encode('utf-8')).hexdigest()[:12]}"
        prev_sig = self.store.get_signal(sig_id)
        already_pushed = bool(prev_sig.pushed) if prev_sig else False

        sig = Signal(
            signal_id=sig_id,
            event_id=ev.event_id,
            symbol=sym,
            strategy_id=strategy.id,
            impact_score=int(result["impact_score"]),
            direction=result["direction"],
            horizon=result["horizon"],
            transmission_path=result["transmission_path"],
            thesis_collision=bool(result["thesis_collision"]),
            summary=result["summary"],
            analysis_md=result["analysis_md"],
            valuation=valuation,
            pushed=already_pushed,
        )
        saved_sig = self.store.upsert_signal(sig)

        # Write back structured historical facts for future decisions (idempotent on retry)
        self._write_facts(sym, saved_sig.signal_id, ev.event_id, result.get("facts") or [])

        # Severity-routed push notification
        pushed = already_pushed
        event_kind = "macro" if ev.event_type == "macro" else ("price_trigger" if ev.event_type == "price_trigger" else "signal")
        should_push = (
            not already_pushed
            and (
                saved_sig.impact_score >= strategy.push_min_impact
                or saved_sig.thesis_collision
                or event_kind in {"macro", "price_trigger"}
            )
        )
        if should_push:
            dir_label = _format_direction_label(
                saved_sig.direction, self.providers.get_ui_locale()
            )
            alert = AlertPayload(
                alert_id=f"alt_{uuid.uuid4().hex[:10]}",
                severity="critical" if saved_sig.thesis_collision else ("warning" if saved_sig.impact_score >= 8 else "info"),
                title=f"[{sym}] {saved_sig.impact_score}/10 · {dir_label} · {ev.title[:42]}",
                body=saved_sig.summary,
                symbol=sym,
                impact_score=saved_sig.impact_score,
                strategy_id=strategy.id,
                signal_id=saved_sig.signal_id,
                url=ev.url or None,
                thesis_collision=saved_sig.thesis_collision,
            )
            res = await self.notifiers.dispatch(alert, event_kind=event_kind)
            pushed = any(r.get("ok") for r in res)
            if pushed:
                saved_sig.pushed = True
                saved_sig = self.store.upsert_signal(saved_sig)

        self._broadcast_signal_event(saved_sig, ev)
        if payload.get("manual"):
            self._broadcast_quote_event(
                "analysis_status",
                {
                    "status": "done",
                    "event_id": ev.event_id,
                    "symbol": sym,
                    "strategy_id": strategy.id,
                    "signal_id": saved_sig.signal_id,
                },
            )

        self.trajectory.record(
            run_id,
            "l3_deep_analyze",
            f"[{sym}] {strategy.name} → 评分 {saved_sig.impact_score}/10 | 推送={pushed} | 沉淀事实={len(result.get('facts') or [])}",
            symbol=sym,
            payload={
                "signal_id": saved_sig.signal_id,
                "valuation_mos": valuation.margin_of_safety_pct if valuation else None,
                "manual": bool(payload.get("manual", False)),
            },
        )
        return saved_sig

    async def _handle_macro_release(
        self, run_id: str, payload: dict[str, Any], *, job_key: str | None = None
    ) -> None:
        sub = self.store.get_macro_subscription(str(payload["macro_id"]))
        if not sub:
            return
        actual = str(payload.get("actual_value") or sub.actual_value or "已公布")
        consensus = str(payload.get("consensus_value") or sub.consensus_value or "无一致预期")
        prev = str(payload.get("previous_value") or sub.previous_value or "—")

        title = f"[宏观订阅] {sub.name}：实值 {actual}{sub.unit}（预期 {consensus}{sub.unit} / 前值 {prev}{sub.unit}）"
        summary = f"宏观指标发布触发自动传导总结，影响标的：{', '.join(sub.sensitivity_symbols)}"
        body = f"{summary}\n\n指标备注：{sub.notes}"

        base_key = str(
            job_key
            or payload.get("idempotency_key")
            or f"macro:{sub.macro_id}:{actual}:{consensus}:{prev}"
        )
        evt_idem = f"macro_evt:{hashlib.sha1(base_key.encode('utf-8')).hexdigest()[:16]}"
        evt_id = f"evt_{hashlib.sha1(evt_idem.encode('utf-8')).hexdigest()[:12]}"

        ev = RawEvent(
            event_id=evt_id,
            source_id="us_macro_calendar",
            event_type="macro",
            symbols=list(sub.sensitivity_symbols),
            industries=["美国宏观"],
            title=title,
            summary=summary,
            body=body,
            url="",
            published_at=utc_now_iso(),
            raw_meta={"macro_id": sub.macro_id, "actual": actual, "consensus": consensus, "previous": prev},
            idempotency_key=evt_idem,
        )
        saved_ev, _ = self.store.insert_raw_event(ev)

        affected = sub.sensitivity_symbols[:3] if sub.sensitivity_symbols else [t.symbol for t in self.store.list_tickers()[:1]]
        enqueued = 0
        run_auto_ai = bool(payload.get("manual")) or bool(self.providers.get_config().auto_analyze)
        for sym in affected:
            profile = self.store.get_ticker(sym)
            if not profile:
                continue
            sid = "macro-catalyst" if "macro-catalyst" in [p.id for p in self.strategies.list()] else profile.default_strategy_id
            if not run_auto_ai:
                sig = Signal(
                    signal_id=f"sig_{hashlib.sha1(f'macro_raw:{saved_ev.event_id}:{sym}:{sid}'.encode('utf-8')).hexdigest()[:12]}",
                    event_id=saved_ev.event_id,
                    symbol=sym,
                    strategy_id=sid,
                    impact_score=9 if sub.importance == "critical" else 8,
                    direction="mixed",
                    horizon="quarter",
                    transmission_path=f"MACRO -> {sym}",
                    thesis_collision=False,
                    summary=summary,
                    analysis_md=f"{summary}\n\nAI analysis is manual-only. Click AI Analyze to run deep attribution.",
                    pushed=False,
                )
                saved_sig = self.store.upsert_signal(sig)
                self._broadcast_signal_event(saved_sig, saved_ev)
                continue
            deep_idem = f"deep:{saved_ev.event_id}:{sym}:{sid}"
            _, created = self.store.enqueue_job(
                "deep_analyze",
                {
                    "event_id": saved_ev.event_id,
                    "symbol": sym,
                    "strategy_id": sid,
                    "idempotency_key": deep_idem,
                    "gate": {
                        "impact_score": 9 if sub.importance == "critical" else 8,
                        "direction": "mixed",
                        "horizon": "quarter",
                        "thesis_collision": False,
                        "summary": summary,
                    },
                },
                idempotency_key=deep_idem,
                priority=92,
            )
            if created:
                enqueued += 1

        self.trajectory.record(
            run_id,
            "macro_release_dispatched",
            f"宏观订阅入队分析：{sub.name} (实值 {actual}{sub.unit}, 新增 {enqueued} 个标的)",
            payload={"macro_id": sub.macro_id, "affected": affected, "enqueued": enqueued},
        )

    async def _handle_price_trigger(
        self, run_id: str, payload: dict[str, Any], *, job_key: str | None = None
    ) -> None:
        sym = str(payload["symbol"]).upper()
        profile = self.store.get_ticker(sym)
        if not profile:
            return
        reason = str(payload["reason"])
        recent_events = self.store.list_raw_events(sym, limit=5)
        context_lines = [f"- {e.title} ({e.published_at[:10]})" for e in recent_events] or ["- 暂未抓到近 24h 新增公告，建议手动触发扫描核查"]

        base_key = str(
            job_key
            or payload.get("idempotency_key")
            or f"ptrig:{payload.get('trigger_id', sym)}:{payload.get('price')}:{payload.get('rule_type')}"
        )
        evt_idem = f"ptrig_evt:{hashlib.sha1(base_key.encode('utf-8')).hexdigest()[:16]}"
        evt_id = f"evt_{hashlib.sha1(evt_idem.encode('utf-8')).hexdigest()[:12]}"

        ev = RawEvent(
            event_id=evt_id,
            source_id="quote_poller",
            event_type="price_trigger",
            symbols=[sym],
            industries=[profile.sector] if profile.sector else [],
            title=f"[盯盘触发] {sym} {reason}",
            summary=f"价格/估值触发自动归因分析，已聚合 {len(recent_events)} 条近期相关事件。",
            body="触发原因：\n" + reason + "\n\n近期相关事件汇总：\n" + "\n".join(context_lines),
            url="",
            published_at=utc_now_iso(),
            raw_meta=payload,
            idempotency_key=evt_idem,
        )
        saved_ev, _ = self.store.insert_raw_event(ev)

        sid = str(payload.get("strategy_id") or profile.default_strategy_id)
        if self.providers.get_config().auto_analyze and self.providers.is_reasoning_configured():
            deep_idem = f"deep:{saved_ev.event_id}:{sym}:{sid}"
            self.store.enqueue_job(
                "deep_analyze",
                {
                    "event_id": saved_ev.event_id,
                    "symbol": sym,
                    "strategy_id": sid,
                    "idempotency_key": deep_idem,
                    "gate": {
                        "impact_score": 8,
                        "direction": "bullish" if payload.get("rule_type") == "valuation_mos_gte" else "mixed",
                        "horizon": "quarter",
                        "thesis_collision": payload.get("rule_type") == "price_below",
                        "summary": reason,
                    },
                },
                idempotency_key=deep_idem,
                priority=92,
            )
            return

        # Even without an LLM key, persist the real price/valuation trigger signal and dispatch alerts
        sig_id = f"sig_{hashlib.sha1(f'ptrig_raw:{saved_ev.event_id}:{sym}:{sid}'.encode('utf-8')).hexdigest()[:12]}"
        prev_sig = self.store.get_signal(sig_id)
        already_pushed = bool(prev_sig.pushed) if prev_sig else False
        strategy = self.strategies.get(sid)
        valuation = self.context_builder.compute_valuation(sym, strategy)
        sig = Signal(
            signal_id=sig_id,
            event_id=saved_ev.event_id,
            symbol=sym,
            strategy_id=sid,
            impact_score=8,
            direction="bullish" if payload.get("rule_type") == "valuation_mos_gte" else "mixed",
            horizon="quarter",
            transmission_path=f"PRICE_TRIGGER -> {sym}",
            thesis_collision=payload.get("rule_type") == "price_below",
            summary=reason,
            analysis_md=(
                f"{reason}\n\n"
                "AI analysis is manual-only. Click AI Analyze on this card for deep attribution."
            ),
            valuation=valuation,
            pushed=already_pushed,
        )
        saved_sig = self.store.upsert_signal(sig)
        if not already_pushed:
            dir_label = _format_direction_label(
                saved_sig.direction, self.providers.get_ui_locale()
            )
            alert = AlertPayload(
                alert_id=f"alt_{uuid.uuid4().hex[:10]}",
                severity="critical" if saved_sig.thesis_collision else "warning",
                title=f"[{sym}] 8/10 · {dir_label} · {saved_ev.title[:42]}",
                body=reason,
                symbol=sym,
                impact_score=8,
                strategy_id=sid,
                signal_id=saved_sig.signal_id,
                thesis_collision=saved_sig.thesis_collision,
            )
            res = await self.notifiers.dispatch(alert, event_kind="price_trigger")
            if any(r.get("ok") for r in res):
                saved_sig.pushed = True
                saved_sig = self.store.upsert_signal(saved_sig)
        self._broadcast_signal_event(saved_sig, saved_ev)

    def _write_facts(self, symbol: str, signal_id: str, event_id: str, raw_facts: list[dict[str, Any]]) -> None:
        now = utc_now_iso()
        for idx, f in enumerate(raw_facts[:6]):
            if not isinstance(f, dict) or not f.get("label"):
                continue
            num_val = f.get("numeric_value")
            try:
                num_float = float(num_val) if num_val is not None else None
            except (TypeError, ValueError):
                num_float = None
            label = str(f["label"])[:80]
            fid = f"fact_{hashlib.sha1(f'{signal_id}:{idx}:{label}'.encode('utf-8')).hexdigest()[:12]}"
            self.store.add_analysis_fact(
                AnalysisFact(
                    fact_id=fid,
                    symbol=symbol,
                    signal_id=signal_id,
                    event_id=event_id,
                    fact_type=str(f.get("fact_type") or "metric"),
                    label=label,
                    value_text=str(f.get("value_text") or "")[:200],
                    numeric_value=num_float,
                    direction=f.get("direction") if f.get("direction") in {"bullish", "bearish", "neutral", "mixed"} else "neutral",
                    observed_at=now,
                    created_at=now,
                )
            )

    # ---------------- Interactive AI Chat & Behavior Insights ----------------

    async def chat_with_ticker(self, symbol: str, message: str, strategy_id: str | None = None) -> tuple[ChatMessage, ChatMessage]:
        sym = symbol.upper().strip()
        profile = self.store.get_ticker(sym)
        if not profile:
            raise KeyError(f"Ticker not found: {sym}")
        strategy = self.strategies.get(strategy_id or profile.default_strategy_id)
        user_msg = self.store.add_chat_message(
            ChatMessage(
                msg_id=f"msg_{uuid.uuid4().hex[:12]}",
                symbol=sym,
                role="user",
                content=message.strip(),
                strategy_id=strategy.id,
            )
        )
        ctx, val = await self.context_builder.build(sym, message, strategy)
        reply_text = await self.providers.chat_reply(
            symbol=sym,
            user_message=message,
            strategy=strategy,
            context_text=ctx,
            valuation=val,
        )
        asst_msg = self.store.add_chat_message(
            ChatMessage(
                msg_id=f"msg_{uuid.uuid4().hex[:12]}",
                symbol=sym,
                role="assistant",
                content=reply_text,
                strategy_id=strategy.id,
            )
        )
        return user_msg, asst_msg

    async def _build_chat_messages(
        self,
        sym: str,
        message: str,
        strategy: Any | None,
        *,
        history: list[ChatMessage],
    ) -> list[dict[str, Any]]:
        profile = self.store.get_ticker(sym)
        ctx_strategy = strategy or (self.strategies.get(profile.default_strategy_id) if profile else self.strategies.list()[0])
        ctx, _val = await self.context_builder.build(sym, message, ctx_strategy)
        if strategy is not None:
            sys_prompt = (
                f"You are Wombat Watcher's real-time investment research partner, focused on {sym} "
                f"using strategy \"{strategy.name}\".\n"
                f"{strategy.lens_md[:2500]}\n"
                "Language requirement: Always reply in the same language as the user's latest message.\n"
                "Use clean, evidence-based Markdown structure; cite the provided Decimal valuation and historical notes; never issue trade execution orders.\n\n"
            )
        else:
            sys_prompt = (
                f"You are Wombat Watcher's real-time investment research partner, focused on {sym} "
                "(general research mode, no specific strategy template).\n"
                "Language requirement: Always reply in the same language as the user's latest message.\n"
                "Use clean, evidence-based Markdown structure; cite the provided Decimal valuation and historical notes; never issue trade execution orders.\n\n"
            )
        sys_prompt += (
            "Current ticker context:\n"
            f"{ctx[:4800]}\n\n"
            "You can call read-only research tools as needed: search_local_memory, get_portfolio_overview, "
            "get_ticker_snapshot, get_recent_signals, get_macro_calendar, calc_valuation_scenario."
        )
        if self.mcp.has_enabled_tools():
            directory = self.mcp.connected_servers_directory()
            sys_prompt += (
                "\n\nConnected external MCP Servers (deferred discovery):\n"
                f"{directory}\n"
                "When external data is needed, call `mcp_tool_search` first to inspect tool schemas, "
                "then call `mcp_call_tool` to execute."
            )
        messages: list[dict[str, Any]] = [{"role": "system", "content": sys_prompt}]

        def _append_normalized(role: str, content: str) -> None:
            cleaned = (content or "").strip()
            if not cleaned:
                return
            if len(messages) > 1 and messages[-1]["role"] == role:
                prev = str(messages[-1]["content"])
                if prev != cleaned:
                    messages[-1]["content"] = f"{prev}\n\n{cleaned}"
                return
            messages.append({"role": role, "content": cleaned})

        for h in history:
            if h.role in ("user", "assistant"):
                _append_normalized(h.role, h.content)
        _append_normalized("user", message)
        return messages

    def clear_chat_history(self, symbol: str) -> int:
        sym = symbol.upper().strip()
        stale_ids = [
            aid for aid, st in self._pending_mcp_approvals.items() if st.get("symbol") == sym
        ]
        for aid in stale_ids:
            self._pending_mcp_approvals.pop(aid, None)
        return self.store.clear_chat_messages(sym)

    def _store_pending_approval(
        self,
        symbol: str,
        strategy_id: str | None,
        pending_call: dict[str, Any],
        remaining_calls: list[dict[str, Any]],
        messages: list[dict[str, Any]],
        tool_events: list[dict[str, Any]],
    ) -> dict[str, Any]:
        approval_id = f"apr_{uuid.uuid4().hex[:12]}"
        if len(self._pending_mcp_approvals) >= 50:
            oldest_key = next(iter(self._pending_mcp_approvals))
            self._pending_mcp_approvals.pop(oldest_key, None)
        self._pending_mcp_approvals[approval_id] = {
            "symbol": symbol,
            "strategy_id": strategy_id,
            "pending_call": pending_call,
            "remaining_calls": remaining_calls,
            "messages": messages,
            "tool_events": tool_events,
        }
        return {
            "approval_id": approval_id,
            "symbol": symbol,
            **pending_call,
        }

    async def chat_with_ticker_interactive(
        self,
        symbol: str,
        message: str,
        strategy_id: str | None = None,
    ) -> dict[str, Any]:
        sym = symbol.upper().strip()
        profile = self.store.get_ticker(sym)
        if not profile:
            raise KeyError(f"Ticker not found: {sym}")
        if not self.providers.is_reasoning_configured():
            from app.plugins.providers import ProviderNotConfiguredError
            raise ProviderNotConfiguredError(
                "Reasoning model is not configured. Go to Plugins & Settings -> Model Router to set Base URL, Model, and API Key."
            )
        clean_strat_id = (strategy_id or "").strip()
        strategy = self.strategies.get(clean_strat_id) if clean_strat_id and clean_strat_id.lower() != "none" else None
        stored_strategy_id = strategy.id if strategy is not None else None
        prior_history = self.store.list_chat_messages(sym, limit=16)
        user_msg = self.store.add_chat_message(
            ChatMessage(
                msg_id=f"msg_{uuid.uuid4().hex[:12]}",
                symbol=sym,
                role="user",
                content=message.strip(),
                strategy_id=stored_strategy_id,
            )
        )
        messages = await self._build_chat_messages(sym, message, strategy, history=prior_history)
        trace_cm = (
            self.langfuse.trace_run(
                name="wombat_watcher.ai_chat",
                session_id=f"ticker:{sym}",
                tags=["wombat-watcher", "ai-chat", sym],
                input_data={"symbol": sym, "message": message, "strategy_id": stored_strategy_id},
                metadata={"strategy_id": stored_strategy_id, "symbol": sym},
            )
            if self.langfuse is not None
            else nullcontext(None)
        )
        with trace_cm as trace_handle:
            turn = await self.providers.run_chat_turn(
                messages,
                mcp=self.mcp,
                builtin_tools=self.chat_tools,
            )
            if trace_handle is not None:
                trace_handle.set_output(
                    {"status": turn.get("status"), "content": turn.get("content", "")},
                    metadata={"tool_count": len(turn.get("tool_events") or [])},
                )
        return self._finalize_chat_turn(sym, stored_strategy_id, user_msg, turn)

    def _finalize_chat_turn(
        self,
        symbol: str,
        strategy_id: str | None,
        user_msg: ChatMessage | None,
        turn: dict[str, Any],
    ) -> dict[str, Any]:
        if turn["status"] == "needs_approval":
            pending_payload = self._store_pending_approval(
                symbol,
                strategy_id,
                turn["pending_call"],
                turn.get("remaining_calls") or [],
                turn["messages"],
                turn.get("tool_events") or [],
            )
            return {
                "user": user_msg,
                "assistant": None,
                "pending_approval": pending_payload,
                "tool_events": turn.get("tool_events") or [],
            }

        asst_msg = self.store.add_chat_message(
            ChatMessage(
                msg_id=f"msg_{uuid.uuid4().hex[:12]}",
                symbol=symbol,
                role="assistant",
                content=str(turn.get("content") or ""),
                strategy_id=strategy_id,
            )
        )
        return {
            "user": user_msg,
            "assistant": asst_msg,
            "pending_approval": None,
            "tool_events": turn.get("tool_events") or [],
        }

    async def resolve_mcp_approval(self, approval_id: str, *, approved: bool) -> dict[str, Any]:
        state = self._pending_mcp_approvals.pop(approval_id, None)
        if not state:
            raise KeyError(f"Approval request not found or already resolved: {approval_id}")
        pending_call = state["pending_call"]
        tool_name = str(pending_call["tool_name"])
        server_id = str(pending_call.get("server_id") or "")
        arguments = pending_call.get("arguments") or {}
        tool_events = list(state.get("tool_events") or [])
        messages = list(state["messages"])

        if approved:
            try:
                result_text = await self.mcp.call_tool(tool_name, arguments)
                tool_events.append({"kind": "call", "tool_name": tool_name, "server_id": server_id, "ok": True, "approved": True})
            except Exception as exc:
                result_text = f"MCP tool call failed: {exc}"
                tool_events.append({"kind": "call", "tool_name": tool_name, "server_id": server_id, "ok": False, "approved": True})
        else:
            result_text = "User rejected execution of this MCP tool."
            tool_events.append({"kind": "call", "tool_name": tool_name, "server_id": server_id, "ok": False, "rejected": True})

        messages.append({
            "role": "tool",
            "tool_call_id": str(pending_call["tool_call_id"]),
            "name": tool_name,
            "content": result_text,
        })
        turn = await self.providers.run_chat_turn(
            messages,
            mcp=self.mcp,
            builtin_tools=self.chat_tools,
            pending_calls=state.get("remaining_calls") or [],
            tool_events=tool_events,
        )
        return self._finalize_chat_turn(state["symbol"], state["strategy_id"], None, turn)

    async def stream_chat_with_ticker(
        self,
        symbol: str,
        message: str,
        strategy_id: str | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        sym = symbol.upper().strip()
        profile = self.store.get_ticker(sym)
        if not profile:
            raise KeyError(f"Ticker not found: {sym}")
        if not self.providers.is_reasoning_configured():
            from app.plugins.providers import ProviderNotConfiguredError
            raise ProviderNotConfiguredError(
                "Reasoning model is not configured. Go to Plugins & Settings -> Model Router to set Base URL, Model, and API Key."
            )
        clean_strat_id = (strategy_id or "").strip()
        strategy = self.strategies.get(clean_strat_id) if clean_strat_id and clean_strat_id.lower() != "none" else None
        stored_strategy_id = strategy.id if strategy is not None else None
        prior_history = self.store.list_chat_messages(sym, limit=16)
        user_msg = self.store.add_chat_message(
            ChatMessage(
                msg_id=f"msg_{uuid.uuid4().hex[:12]}",
                symbol=sym,
                role="user",
                content=message.strip(),
                strategy_id=stored_strategy_id,
            )
        )
        yield {"event": "user_saved", "user": user_msg.model_dump()}

        messages = await self._build_chat_messages(sym, message, strategy, history=prior_history)
        trace_cm = (
            self.langfuse.trace_run(
                name="wombat_watcher.ai_chat",
                session_id=f"ticker:{sym}",
                tags=["wombat-watcher", "ai-chat", sym],
                input_data={"symbol": sym, "message": message, "strategy_id": stored_strategy_id},
                metadata={"strategy_id": stored_strategy_id, "symbol": sym, "stream": True},
            )
            if self.langfuse is not None
            else nullcontext(None)
        )
        with trace_cm as trace_handle:
            async for ev in self.providers.run_chat_turn_stream(
                messages,
                mcp=self.mcp,
                builtin_tools=self.chat_tools,
            ):
                etype = ev["event"]
                if etype == "needs_approval":
                    pending_payload = self._store_pending_approval(
                        sym,
                        stored_strategy_id,
                        ev["pending_call"],
                        ev.get("remaining_calls") or [],
                        ev["messages"],
                        ev.get("tool_events") or [],
                    )
                    if trace_handle is not None:
                        trace_handle.set_output(
                            {"status": "needs_approval", "tool": pending_payload.get("tool_name")},
                            metadata={"tool_count": len(ev.get("tool_events") or [])},
                        )
                    yield {
                        "event": "needs_approval",
                        "pending_approval": pending_payload,
                        "tool_events": ev.get("tool_events") or [],
                    }
                    return
                if etype == "done":
                    asst_msg = self.store.add_chat_message(
                        ChatMessage(
                            msg_id=f"msg_{uuid.uuid4().hex[:12]}",
                            symbol=sym,
                            role="assistant",
                            content=str(ev.get("content") or ""),
                            strategy_id=stored_strategy_id,
                        )
                    )
                    if trace_handle is not None:
                        trace_handle.set_output(
                            {"status": "done", "content": asst_msg.content},
                            metadata={"tool_count": len(ev.get("tool_events") or [])},
                        )
                    yield {
                        "event": "done",
                        "assistant": asst_msg.model_dump(),
                        "tool_events": ev.get("tool_events") or [],
                    }
                    return
                yield ev

    async def stream_resolve_mcp_approval(
        self,
        approval_id: str,
        *,
        approved: bool,
    ) -> AsyncIterator[dict[str, Any]]:
        state = self._pending_mcp_approvals.pop(approval_id, None)
        if not state:
            raise KeyError(f"Approval request not found or already resolved: {approval_id}")
        pending_call = state["pending_call"]
        tc_id = str(pending_call["tool_call_id"])
        tool_name = str(pending_call["tool_name"])
        server_id = str(pending_call.get("server_id") or "")
        arguments = pending_call.get("arguments") or {}
        tool_events = list(state.get("tool_events") or [])
        messages = list(state["messages"])

        if approved:
            yield {"event": "tool_started", "id": tc_id, "kind": "call", "tool_name": tool_name, "server_id": server_id}
            t0 = time.monotonic()
            try:
                result_text = await self.mcp.call_tool(tool_name, arguments)
                dur = int((time.monotonic() - t0) * 1000)
                rec = {"kind": "call", "tool_name": tool_name, "server_id": server_id, "ok": True, "approved": True, "duration_ms": dur, "preview": result_text[:140].replace("\n", " ")}
                tool_events.append(rec)
                yield {"event": "tool_completed", "id": tc_id, "status": "done", **rec}
            except Exception as exc:
                dur = int((time.monotonic() - t0) * 1000)
                result_text = f"MCP tool call failed: {exc}"
                rec = {"kind": "call", "tool_name": tool_name, "server_id": server_id, "ok": False, "approved": True, "duration_ms": dur, "preview": result_text[:140]}
                tool_events.append(rec)
                yield {"event": "tool_completed", "id": tc_id, "status": "error", **rec}
        else:
            result_text = "User rejected execution of this MCP tool."
            rec = {"kind": "call", "tool_name": tool_name, "server_id": server_id, "ok": False, "rejected": True, "duration_ms": 0}
            tool_events.append(rec)
            yield {"event": "tool_completed", "id": tc_id, "status": "rejected", **rec}

        messages.append({"role": "tool", "tool_call_id": tc_id, "name": tool_name, "content": result_text})
        async for ev in self.providers.run_chat_turn_stream(
            messages,
            mcp=self.mcp,
            builtin_tools=self.chat_tools,
            pending_calls=state.get("remaining_calls") or [],
            tool_events=tool_events,
        ):
            etype = ev["event"]
            if etype == "needs_approval":
                pending_payload = self._store_pending_approval(
                    state["symbol"],
                    state["strategy_id"],
                    ev["pending_call"],
                    ev.get("remaining_calls") or [],
                    ev["messages"],
                    ev.get("tool_events") or [],
                )
                yield {
                    "event": "needs_approval",
                    "pending_approval": pending_payload,
                    "tool_events": ev.get("tool_events") or [],
                }
                return
            if etype == "done":
                asst_msg = self.store.add_chat_message(
                    ChatMessage(
                        msg_id=f"msg_{uuid.uuid4().hex[:12]}",
                        symbol=state["symbol"],
                        role="assistant",
                        content=str(ev.get("content") or ""),
                        strategy_id=state["strategy_id"],
                    )
                )
                yield {
                    "event": "done",
                    "assistant": asst_msg.model_dump(),
                    "tool_events": ev.get("tool_events") or [],
                }
                return
            yield ev

    def generate_behavior_mirror(self) -> list[BehaviorInsight]:
        actions = self.store.list_action_entries(limit=100)
        notes = self.store.list_thought_notes(limit=100)
        signals = self.store.list_signals(limit=100)
        facts = self.store.list_analysis_facts(limit=100)
        tickers = self.store.list_tickers()

        insights: list[BehaviorInsight] = []
        now = utc_now_iso()

        # 1. Checklist discipline ratio
        checked_actions = [a for a in actions if a.checklist]
        if checked_actions:
            total_items = sum(len(a.checklist) for a in checked_actions)
            done_items = sum(sum(1 for i in a.checklist if i.get("checked")) for a in checked_actions)
            pct = round((done_items / total_items) * 100, 1) if total_items else 0.0
            insights.append(
                BehaviorInsight(
                    insight_id=f"ins_{uuid.uuid4().hex[:10]}",
                    scope="portfolio",
                    title=f"交易前纪律清单完成率 {pct}%",
                    pattern_type="discipline" if pct >= 80 else "bias",
                    evidence_summary=f"共记录 {len(actions)} 笔手工操作，其中 {len(checked_actions)} 笔完成了自检（勾选 {done_items}/{total_items} 项）。",
                    guidance="每次在 Cmd+J 记录买入/加仓前，若清单完成率低于 80%，建议延迟一天冷静核查证伪红线。",
                    created_at=now,
                )
            )

        # 2. Holdings vs Watching thesis concentration
        holdings = [t for t in tickers if t.status == "holding"]
        missing_kill = [t.symbol for t in holdings if not t.kill_switch.strip()]
        if missing_kill:
            insights.append(
                BehaviorInsight(
                    insight_id=f"ins_{uuid.uuid4().hex[:10]}",
                    scope="portfolio",
                    title="部分持仓缺少证伪红线 (Kill Switch)",
                    pattern_type="bias",
                    evidence_summary=f"以下持仓标的尚未填写清晰的证伪条件：{', '.join(missing_kill)}。",
                    guidance="在没有跌之前先写下“什么情况下我承认看错了”，能显著降低突发利空时的情绪化决策。",
                    created_at=now,
                )
            )
        else:
            insights.append(
                BehaviorInsight(
                    insight_id=f"ins_{uuid.uuid4().hex[:10]}",
                    scope="portfolio",
                    title="持仓标的均已明确证伪红线",
                    pattern_type="strength",
                    evidence_summary=f"当前 {len(holdings)} 只持仓标的（{', '.join(t.symbol for t in holdings)}）全部具备书面 thesis 与 kill switch。",
                    guidance="每季财报后用历史 analysis_facts 逐条复核证伪条件，防止论点无声漂移。",
                    created_at=now,
                )
            )

        # 3. High-impact collision & reflection density
        collisions = [s for s in signals if s.thesis_collision]
        insights.append(
            BehaviorInsight(
                insight_id=f"ins_{uuid.uuid4().hex[:10]}",
                scope="portfolio",
                title=f"累计沉淀 {len(facts)} 条历史事实与 {len(notes)} 篇思考笔记",
                pattern_type="drift",
                evidence_summary=f"共检测到 {len(collisions)} 次逻辑冲突警告，系统已将关键指标与估值假设写入本地 FTS5 知识库。",
                guidance="当某一标的连续出现 2 次以上 thesis_collision 信号时，务必补充一篇复盘笔记，避免“只看不记”。",
                created_at=now,
            )
        )

        self.store.clear_behavior_insights()
        for ins in insights:
            self.store.add_behavior_insight(ins)
        return insights

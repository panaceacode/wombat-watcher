from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Callable

from app.config import load_settings
from app.harness.models import AlertPayload, RawEvent
from app.runtime import AppRuntime, create_runtime


def test_event_queue_idempotency_and_fact_writeback(
    tmp_path: Path, enable_stub_llm: Callable[[AppRuntime], None]
) -> None:
    settings = load_settings(db_path=tmp_path / "q.db", worker_enabled=False)
    rt = create_runtime(settings)
    try:
        enable_stub_llm(rt)
        ev = RawEvent(
            event_id="evt_test_earnings",
            source_id="rss_test",
            event_type="filing",
            symbols=["GOOGL"],
            industries=["云与数字广告"],
            title="GOOGL 8-K: Cloud guidance raised with strong operating margin",
            summary="Cloud operating margin beats expectations; CapEx stable.",
            body="Detailed filing text for GOOGL 8-K test.",
            idempotency_key="test:googl:8k:1",
        )
        _, created1 = rt.store.insert_raw_event(ev)
        _, created2 = rt.store.insert_raw_event(ev)
        assert created1 is True
        assert created2 is False

        _, enq1 = rt.store.enqueue_job(
            "ingest_event",
            {"event_id": ev.event_id, "symbol": "GOOGL"},
            idempotency_key="ingest:evt_test_earnings:GOOGL",
        )
        _, enq2 = rt.store.enqueue_job(
            "ingest_event",
            {"event_id": ev.event_id, "symbol": "GOOGL"},
            idempotency_key="ingest:evt_test_earnings:GOOGL",
        )
        assert enq1 is True
        assert enq2 is False

        before_facts = len(rt.store.list_analysis_facts("GOOGL"))
        processed = asyncio.run(rt.sentinel.drain_queue(limit=10))
        assert processed >= 2  # ingest_event promotes to deep_analyze

        after_facts = rt.store.list_analysis_facts("GOOGL")
        assert len(after_facts) > before_facts
        assert rt.store.queue_stats()["pending"] == 0

        # High-impact filing must queue a desktop native notification
        alerts = rt.notifiers.drain_desktop_alerts()
        assert any(a.symbol == "GOOGL" for a in alerts)
    finally:
        rt.store.close()


def test_price_and_valuation_mos_trigger_with_cooldown(
    tmp_path: Path, enable_stub_llm: Callable[[AppRuntime], None]
) -> None:
    settings = load_settings(db_path=tmp_path / "t.db", worker_enabled=False)
    rt = create_runtime(settings)
    try:
        enable_stub_llm(rt)
        # Set manual target_fair_value=193.20 and live price 140 => MoS ~27.5% >= 20%
        googl = rt.store.get_ticker("GOOGL")
        assert googl is not None
        googl.metrics = {"fcf_per_share": 6.90, "target_fair_value": 193.20}
        googl.last_price = 140.0
        googl.prev_close = 189.40
        googl.intraday_change_pct = -26.08
        rt.store.upsert_ticker(googl)

        fired1 = rt.sentinel.evaluate_triggers_for_symbol("GOOGL")
        assert fired1 >= 1

        # Second immediate tick must honor cooldown and NOT re-fire
        googl.last_price = 139.0
        rt.store.upsert_ticker(googl)
        fired2 = rt.sentinel.evaluate_triggers_for_symbol("GOOGL")
        assert fired2 == 0

        done = asyncio.run(rt.sentinel.drain_queue(limit=5))
        assert done >= 2  # price_trigger + promoted deep_analyze
        sigs = rt.store.list_signals(symbol="GOOGL", limit=5)
        assert any("盯盘触发" in (s.event_title or "") for s in sigs)
    finally:
        rt.store.close()


def test_macro_release_trigger_and_notifier_routing(
    tmp_path: Path, enable_stub_llm: Callable[[AppRuntime], None]
) -> None:
    settings = load_settings(db_path=tmp_path / "m.db", worker_enabled=False)
    rt = create_runtime(settings)
    try:
        enable_stub_llm(rt)
        rt.sentinel.enqueue_macro_trigger("fomc_decision", actual_value="4.00-4.25", consensus_value="4.25-4.50")
        done = asyncio.run(rt.sentinel.drain_queue(limit=5))
        # 1 macro_release job + 3 per-symbol deep_analyze jobs promoted and drained
        assert done == 4
        alerts = rt.notifiers.drain_desktop_alerts()
        assert len(alerts) >= 1
        assert any("FOMC" in a.title for a in alerts)

        # Verify severity routing rules
        bark_cfg = rt.notifiers.update_config("bark", {"enabled": True, "min_impact": 8, "push_on_collision": True})
        assert rt.notifiers.should_route(
            bark_cfg,
            AlertPayload(alert_id="a1", title="low", body="x", impact_score=5),
            event_kind="signal",
        ) is False
        assert rt.notifiers.should_route(
            bark_cfg,
            AlertPayload(alert_id="a2", title="col", body="x", impact_score=5, thesis_collision=True),
            event_kind="signal",
        ) is True
    finally:
        rt.store.close()

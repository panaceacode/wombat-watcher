from __future__ import annotations

import asyncio
import logging
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import load_settings
from app.harness.models import (
    AlertPayload,
    AnalysisFact,
    ChatMessage,
    RawEvent,
    Signal,
    ThoughtNote,
    TickerProfile,
    ValuationSpec,
)
from app.main import create_app
from app.plugins.notifiers import NotifierRegistry
from app.plugins.providers import ModelRouter
from app.plugins.sources import (
    SourceRegistry,
    extract_finnhub_metrics,
    parse_fred_csv,
    parse_rss_xml,
)
from app.plugins.strategies import StrategyRegistry
from app.runtime import AppRuntime, create_runtime
from app.storage.seed import seed_if_empty
from app.storage.sqlite_store import SQLiteStore


# ---------------- Batch A: Queue, Retry Idempotency & Ordering ----------------


def test_requeue_stale_processing_jobs_and_start_recovery(tmp_path: Path) -> None:
    settings = load_settings(db_path=tmp_path / "stale.db", worker_enabled=False)
    rt = create_runtime(settings)
    try:
        j1, _ = rt.store.enqueue_job(
            "ingest_event", {"event_id": "e1", "symbol": "NVDA"}, "stale:1", max_attempts=3
        )
        j2, _ = rt.store.enqueue_job(
            "ingest_event", {"event_id": "e2", "symbol": "GOOGL"}, "stale:2", max_attempts=1
        )
        c1 = rt.store.claim_next_job()
        c2 = rt.store.claim_next_job()
        assert c1 is not None and c2 is not None
        assert rt.store.queue_stats()["processing"] == 2

        recovered = rt.store.requeue_stale_processing_jobs()
        assert recovered == 2

        stats = rt.store.queue_stats()
        assert stats["processing"] == 0
        assert stats["pending"] == 1
        assert stats["failed"] == 1

        # Re-check j1 is pending and j2 is failed
        pending_ids = {q.queue_id for q in rt.store.list_queue_items(status="pending")}
        failed_ids = {q.queue_id for q in rt.store.list_queue_items(status="failed")}
        assert j1.queue_id in pending_ids
        assert j2.queue_id in failed_ids

        # Also verify fail_job retries with backoff and then transitions to failed
        c1_retry = rt.store.claim_next_job()
        assert c1_retry is not None and c1_retry.queue_id == j1.queue_id
        rt.store.fail_job(j1.queue_id, "temp error", retry_delay_seconds=0)
        assert rt.store.queue_stats()["pending"] == 1
        rt.store.claim_next_job()
        rt.store.fail_job(j1.queue_id, "temp error 2", retry_delay_seconds=0)
        rt.store.claim_next_job()
        rt.store.fail_job(j1.queue_id, "final error", retry_delay_seconds=0)
        assert rt.store.queue_stats()["failed"] == 2
    finally:
        rt.store.close()


def test_sentinel_start_recovers_stale_jobs(tmp_path: Path) -> None:
    settings = load_settings(db_path=tmp_path / "start_rec.db", worker_enabled=True)
    rt = create_runtime(settings)
    try:
        rt.store.enqueue_job(
            "ingest_event", {"event_id": "missing", "symbol": "NVDA"}, "start:1", max_attempts=3
        )
        claimed = rt.store.claim_next_job()
        assert claimed is not None
        assert rt.store.queue_stats()["processing"] == 1

        async def _boot_and_stop() -> None:
            await rt.sentinel.start()
            await asyncio.sleep(0.05)
            await rt.sentinel.stop()

        asyncio.run(_boot_and_stop())
        assert rt.store.queue_stats()["processing"] == 0
    finally:
        rt.store.close()


def test_macro_and_price_trigger_retry_idempotency(
    tmp_path: Path, enable_stub_llm: Callable[[AppRuntime], None]
) -> None:
    settings = load_settings(db_path=tmp_path / "idem.db", worker_enabled=False)
    rt = create_runtime(settings)
    try:
        enable_stub_llm(rt)
        # Run _handle_macro_release twice with identical payload/idempotency_key (simulating retry)
        macro_payload = {
            "macro_id": "cpi",
            "actual_value": "2.4",
            "consensus_value": "2.6",
            "previous_value": "2.7",
            "idempotency_key": "macro:cpi:2026122612",
        }
        before_events = len(rt.store.list_raw_events(limit=100))
        asyncio.run(rt.sentinel._handle_macro_release("run_1", macro_payload))
        asyncio.run(rt.sentinel._handle_macro_release("run_2", macro_payload))
        after_events = len(rt.store.list_raw_events(limit=100))
        # Deterministic event key => only 1 RawEvent created
        assert after_events == before_events + 1
        # Per-symbol deep_analyze jobs enqueued (not executed inline in loop)
        assert rt.store.queue_stats()["pending"] == 3

        # Drain queued deep_analyze jobs
        drained = asyncio.run(rt.sentinel.drain_queue(limit=10))
        assert drained == 3

        # Price trigger retry idempotency
        ptrig_payload = {
            "trigger_id": "trg_nvda_pct",
            "symbol": "NVDA",
            "strategy_id": "fundamental-core",
            "price": 120.0,
            "reason": "单日波动超过 ±5%",
            "rule_type": "pct_change_abs",
            "idempotency_key": "ptrig:trg_nvda_pct:202612261200",
        }
        ev_before = len(rt.store.list_raw_events(limit=100))
        asyncio.run(rt.sentinel._handle_price_trigger("run_3", ptrig_payload))
        asyncio.run(rt.sentinel._handle_price_trigger("run_4", ptrig_payload))
        assert len(rt.store.list_raw_events(limit=100)) == ev_before + 1
        assert rt.store.queue_stats()["pending"] == 1
    finally:
        rt.store.close()


def test_scan_sources_drains_promoted_deep_analyze_jobs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    enable_stub_llm: Callable[[AppRuntime], None],
) -> None:
    settings = load_settings(db_path=tmp_path / "scan.db", worker_enabled=False)
    rt = create_runtime(settings)
    try:
        enable_stub_llm(rt)
        events = [
            RawEvent(
                event_id="evt_scan_1",
                source_id="rss_test",
                event_type="filing",
                symbols=["NVDA"],
                title="NVDA 8-K CapEx guidance raised",
                summary="Strong demand",
                idempotency_key="scan:1",
            ),
            RawEvent(
                event_id="evt_scan_2",
                source_id="rss_test",
                event_type="filing",
                symbols=["GOOGL"],
                title="GOOGL 8-K Cloud growth",
                summary="Operating margin up",
                idempotency_key="scan:2",
            ),
        ]

        async def _fake_rss() -> tuple[list[RawEvent], list[str]]:
            return events, []

        async def _fake_sec() -> tuple[list[RawEvent], list[str]]:
            return [], []

        async def _fake_finnhub() -> tuple[list[RawEvent], dict[str, dict[str, float]], list[str]]:
            return [], {}, []

        monkeypatch.setattr(rt.sources, "fetch_rss_events", _fake_rss)
        monkeypatch.setattr(rt.sources, "fetch_sec_edgar_events", _fake_sec)
        monkeypatch.setattr(rt.sources, "fetch_finnhub_news_and_metrics", _fake_finnhub)

        res = asyncio.run(rt.sentinel.scan_sources(drain_immediately=True))
        assert res["inserted_events"] == 2
        assert res["queued_jobs"] == 2
        # Both ingest_event AND promoted deep_analyze jobs drained
        assert rt.store.queue_stats()["pending"] == 0
        assert res["drained_jobs"] >= 4
    finally:
        rt.store.close()


def test_worker_and_scheduler_log_exceptions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    settings = load_settings(
        db_path=tmp_path / "log.db",
        worker_enabled=False,
    )
    rt = create_runtime(settings)
    try:
        async def _boom_worker() -> bool:
            rt.sentinel._running = False
            raise RuntimeError("worker boom")

        async def _boom_sched() -> dict[str, Any]:
            rt.sentinel._running = False
            raise RuntimeError("scheduler boom")

        monkeypatch.setattr(rt.sentinel, "process_next_job", _boom_worker)
        monkeypatch.setattr(rt.sentinel, "refresh_quotes_and_check_triggers", _boom_sched)

        with caplog.at_level(logging.ERROR, logger="app.harness.sentinel"):
            rt.sentinel._running = True
            asyncio.run(rt.sentinel._worker_loop())
            rt.sentinel._running = True
            asyncio.run(rt.sentinel._scheduler_loop())

        assert "worker boom" in caplog.text
        assert "scheduler boom" in caplog.text
    finally:
        rt.store.close()


def test_analyze_event_returns_exact_signal_not_stale(
    tmp_path: Path, enable_stub_llm: Callable[[AppRuntime], None]
) -> None:
    settings = load_settings(db_path=tmp_path / "sig_exact.db", worker_enabled=False)
    app = create_app(settings)
    with TestClient(app) as client:
        rt = app.state.runtime
        enable_stub_llm(rt)
        rt.store.insert_raw_event(
            RawEvent(
                event_id="evt_exact_1",
                source_id="rss_yahoo",
                event_type="filing",
                symbols=["NVDA"],
                title="NVDA 8-K exact signal test",
                idempotency_key="exact:nvda:1",
            )
        )
        rt.store.upsert_signal(
            Signal(
                signal_id="sig_initial_1",
                event_id="evt_exact_1",
                symbol="NVDA",
                strategy_id="fundamental-core",
                impact_score=7,
                summary="initial",
                analysis_md="initial",
            )
        )
        sigs = client.get("/api/signals").json()
        target = sigs[0]
        ev_id = target["event_id"]
        sym = target["symbol"]
        old_strategy = target["strategy_id"]
        new_strategy = "macro-catalyst" if old_strategy != "macro-catalyst" else "fundamental-core"

        # Enqueue 6 high-priority jobs ahead of manual analysis
        for i in range(6):
            rt.store.enqueue_job(
                "ingest_event",
                {"event_id": "nonexistent", "symbol": "NVDA"},
                f"backlog:{i}",
                priority=100,
            )

        # drain_now=False must NOT return the old signal
        no_drain = client.post(
            f"/api/signals/{ev_id}/analyze",
            json={"symbol": sym, "strategy_id": new_strategy, "drain_now": False},
        )
        assert no_drain.status_code == 200
        assert no_drain.json()["signal"] is None

        # drain_now=True must return the exact newly created signal for (event_id, sym, new_strategy)
        res = client.post(
            f"/api/signals/{ev_id}/analyze",
            json={"symbol": sym, "strategy_id": new_strategy, "drain_now": True},
        )
        assert res.status_code == 200
        sig = res.json()["signal"]
        assert sig is not None
        assert sig["event_id"] == ev_id
        assert sig["symbol"] == sym
        assert sig["strategy_id"] == new_strategy
        assert sig["signal_id"] != target["signal_id"]


def test_same_second_rowid_ordering(tmp_path: Path) -> None:
    store = SQLiteStore(tmp_path / "order.db")
    try:
        seed_if_empty(store)
        ts = "2099-01-01T00:00:00+00:00"
        msgs = [
            ("m1", "user", "Q1"),
            ("m2", "assistant", "A1"),
            ("m3", "user", "Q2"),
            ("m4", "assistant", "A2"),
        ]
        for mid, role, content in msgs:
            store.add_chat_message(
                ChatMessage(msg_id=mid, symbol="NVDA", role=role, content=content, created_at=ts)
            )
        listed = store.list_chat_messages("NVDA", limit=10)
        assert [m.msg_id for m in listed] == ["m1", "m2", "m3", "m4"]
        tail = store.list_chat_messages("NVDA", limit=2)
        assert [m.msg_id for m in tail] == ["m3", "m4"]

        store.insert_raw_event(
            RawEvent(
                event_id="evt_ord_1",
                source_id="rss_yahoo",
                event_type="ticker",
                symbols=["NVDA"],
                title="Ordering test event",
                idempotency_key="ord:evt:1",
            )
        )
        for sid, score in [("s_ord_1", 5), ("s_ord_2", 5), ("s_ord_3", 5)]:
            store.upsert_signal(
                Signal(
                    signal_id=sid,
                    event_id="evt_ord_1",
                    symbol="NVDA",
                    strategy_id="fundamental-core",
                    impact_score=score,
                    summary=sid,
                    analysis_md=sid,
                    created_at=ts,
                )
            )
        sig_ids = [s.signal_id for s in store.list_signals(symbol="NVDA", limit=3)]
        assert sig_ids == ["s_ord_3", "s_ord_2", "s_ord_1"]

        for fid in ["f_ord_1", "f_ord_2", "f_ord_3"]:
            store.add_analysis_fact(
                AnalysisFact(
                    fact_id=fid,
                    symbol="NVDA",
                    label=fid,
                    value_text=fid,
                    observed_at=ts,
                    created_at=ts,
                )
            )
        fact_ids = [f.fact_id for f in store.list_analysis_facts("NVDA", limit=3)]
        assert fact_ids == ["f_ord_3", "f_ord_2", "f_ord_1"]
    finally:
        store.close()


# ---------------- Batch B: Security, Sources, Notifiers, Strategies & Validation ----------------


def test_import_main_has_no_db_side_effect_and_cors_restricted(tmp_path: Path) -> None:
    # Importing app.main with WOMBAT_WATCHER_HOME pointing to an empty temp dir must NOT create db file
    env_dir = tmp_path / "isolated_home"
    code = (
        "import os; from pathlib import Path; "
        f"os.environ['WOMBAT_WATCHER_HOME'] = {str(env_dir)!r}; "
        "import app.main; "
        f"assert not (Path({str(env_dir)!r}) / 'wombat_watcher.db').exists(), 'DB created on import!'"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(Path(__file__).resolve().parents[1]),
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stderr

    settings = load_settings(db_path=tmp_path / "cors.db", worker_enabled=False)
    app = create_app(settings)
    with TestClient(app) as client:
        ok = client.get("/healthz", headers={"Origin": "http://localhost:5173"})
        assert ok.headers.get("access-control-allow-origin") == "http://localhost:5173"
        assert ok.headers.get("access-control-allow-credentials") != "true"

        bad = client.get("/healthz", headers={"Origin": "https://evil.example"})
        assert bad.headers.get("access-control-allow-origin") is None


def test_sources_word_boundaries_rss_dates_and_url_validation(tmp_path: Path) -> None:
    store = SQLiteStore(tmp_path / "src.db")
    try:
        seed_if_empty(store)
        settings = load_settings(db_path=tmp_path / "src.db", worker_enabled=False)
        reg = SourceRegistry(store, settings)

        syms, _ = reg._match_symbols_and_industries(
            "Annual revenue continues rising, bullish outlook on nuclear energy", ["NVDA"]
        )
        assert "SOFI" not in syms
        assert "BULL" not in syms
        assert "NVDA" in syms

        syms2, _ = reg._match_symbols_and_industries(
            "NU reports strong ROE; Webull BULL options surge", []
        )
        assert "SOFI" in syms2
        assert "BULL" in syms2

        # RFC 2822 pubDate normalization
        xml = """<?xml version="1.0"?>
        <rss version="2.0"><channel>
          <item>
            <title>Test Item</title>
            <link>https://example.com/a</link>
            <description>Summary</description>
            <pubDate>Mon, 26 Dec 2026 14:30:00 +0000</pubDate>
          </item>
        </channel></rss>"""
        parsed = parse_rss_xml(xml, "rss_test", ["NVDA"])
        assert len(parsed) == 1
        assert parsed[0].published_at == "2026-12-26T14:30:00+00:00"

        # HTML stripping + options chart noise filtering in parse_rss_xml
        gn_xml = """<?xml version="1.0"?>
        <rss version="2.0"><channel>
          <item>
            <title>SPY261223C00687000 Interactive Stock Chart | Yahoo Finance</title>
            <link>https://finance.yahoo.com/quote/SPY261223C00687000</link>
            <description>Option chart noise</description>
            <pubDate>Mon, 28 Dec 2026 05:35:00 +0000</pubDate>
          </item>
          <item>
            <title>Meta AI Chip Update - Reuters</title>
            <link>https://news.google.com/rss/articles/abc</link>
            <description>&lt;a href="https://news.google.com/rss/articles/abc" target="_blank"&gt;Meta AI Chip Update&lt;/a&gt;&amp;nbsp;&amp;nbsp;&lt;font color="#6f6f6f"&gt;Reuters&lt;/font&gt;</description>
            <pubDate>Mon, 28 Dec 2026 05:31:00 +0000</pubDate>
          </item>
        </channel></rss>"""
        gn_parsed = parse_rss_xml(gn_xml, "rss_google_news", [])
        assert len(gn_parsed) == 1
        assert "<a " not in gn_parsed[0].summary
        assert "href=" not in gn_parsed[0].summary
        assert "Meta AI Chip Update" in gn_parsed[0].summary

        # Stop-word & case-sensitive symbol matching (avoid "The", "target", "bull", URLs)
        from app.harness.models import TickerProfile
        store.upsert_ticker(TickerProfile(symbol="KO", name="The Coca-Cola Company", status="watching"))
        store.upsert_ticker(TickerProfile(symbol="BA", name="The Boeing Company", status="watching"))
        store.upsert_ticker(TickerProfile(symbol="TGT", name="Target Corporation", status="watching"))
        store.upsert_ticker(TickerProfile(symbol="META", name="Meta Platforms, Inc.", status="watching"))

        fp_syms, _ = reg._match_symbols_and_industries(
            'The Long-Term Strong Buy Bull Case For Meta <a href="https://news.google.com/rss/articles/x" target="_blank">Meta</a>',
            [],
        )
        assert "META" in fp_syms
        assert "KO" not in fp_syms
        assert "BA" not in fp_syms
        assert "TGT" not in fp_syms
        assert "BULL" not in fp_syms
        assert "SOFI" not in fp_syms
        assert "GOOG" not in fp_syms

        ko_syms, _ = reg._match_symbols_and_industries("Coca-Cola raises guidance", [])
        assert "KO" in ko_syms
        ba_syms, _ = reg._match_symbols_and_industries("Boeing delivers 50 jets", [])
        assert "BA" in ba_syms

        # Custom RSS SSRF validation
        for bad_url in [
            "file:///etc/passwd",
            "http://127.0.0.1:8765/healthz",
            "http://localhost:8765/healthz",
            "http://169.254.169.254/latest/meta-data/",
            "http://10.0.0.5/rss.xml",
            "http://[::ffff:127.0.0.1]:8000/rss",
        ]:
            with pytest.raises(ValueError):
                reg.add_custom_rss("bad", bad_url)

        ok_src = reg.add_custom_rss("ok", "https://example.com/feed.xml", ["NVDA"])
        assert ok_src.config["url"] == "https://example.com/feed.xml"

        # update_config validation
        with pytest.raises(ValueError):
            reg.update_config("rss_yahoo", {"poll_interval_seconds": "invalid"})
        with pytest.raises(ValueError):
            reg.update_config("rss_yahoo", {"source_id": "hijack"})
    finally:
        store.close()


def test_notifiers_bark_slash_escaping_url_validation_and_patch_validation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = SQLiteStore(tmp_path / "notif.db")
    try:
        reg = NotifierRegistry(store)
        captured_urls: list[str] = []

        class _FakeResp:
            def raise_for_status(self) -> None:
                return None

        class _FakeClient:
            def __init__(self, *args: Any, **kwargs: Any) -> None:
                pass

            async def __aenter__(self) -> "_FakeClient":
                return self

            async def __aexit__(self, *args: Any) -> None:
                return None

            async def get(self, url: str) -> _FakeResp:
                captured_urls.append(url)
                return _FakeResp()

        monkeypatch.setattr(httpx, "AsyncClient", _FakeClient)

        reg.update_config(
            "bark",
            {"enabled": True, "config": {"server_url": "https://api.day.app", "device_key": "devkey"}},
        )
        alert = AlertPayload(
            alert_id="a1",
            title="[NVDA] 8/10 · P/B-ROE 更新",
            body="估值 $100/股",
            symbol="NVDA",
            impact_score=8,
        )
        res = asyncio.run(reg.dispatch(alert, event_kind="signal"))
        assert res[0]["ok"] is True
        assert len(captured_urls) == 1
        assert "8%2F10" in captured_urls[0]
        assert "P%2FB-ROE" in captured_urls[0]
        assert "100%2F" in captured_urls[0]

        # SSRF rejection on Bark and Webhook
        with pytest.raises(ValueError):
            reg.update_config("bark", {"config": {"server_url": "http://127.0.0.1:9999"}})
        with pytest.raises(ValueError):
            reg.update_config("feishu", {"config": {"webhook_url": "http://169.254.169.254/hook"}})
        with pytest.raises(ValueError):
            reg.update_config("generic_webhook", {"config": {"webhook_url": "file:///etc/passwd"}})

        # Invalid field validation (must not persist corrupt JSON)
        with pytest.raises(ValueError):
            reg.update_config("bark", {"min_impact": "not_an_int"})
        with pytest.raises(ValueError):
            reg.update_config("bark", {"notifier_id": "hijack"})
        assert any(c.notifier_id == "bark" for c in reg.list_configs())
    finally:
        store.close()


def test_providers_validation_and_llm_enum_coercion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = load_settings(db_path=tmp_path / "prov.db", worker_enabled=False)
    app = create_app(settings)
    with TestClient(app) as client:
        # Invalid tier must return 400 (never 500 AttributeError)
        r1 = client.post("/api/plugins/providers/test?tier=auto_promote_impact")
        assert r1.status_code == 400
        r2 = client.post("/api/plugins/providers/test?tier=typo")
        assert r2.status_code == 400

        # Invalid provider config returns 400/422 (never 500)
        r3 = client.put("/api/plugins/providers", json={"auto_promote_impact": "bad"})
        assert r3.status_code in {400, 422}
        r4 = client.put(
            "/api/plugins/providers",
            json={"reasoning_model": {"provider_type": "openai_compat", "base_url": "file:///etc/passwd"}},
        )
        assert r4.status_code in {400, 422}

        # Localhost Ollama MUST be allowed even with empty API key
        r5 = client.put(
            "/api/plugins/providers",
            json={
                "fast_model": {
                    "provider_type": "openai_compat",
                    "base_url": "http://127.0.0.1:11434/v1",
                    "api_key": "",
                    "model": "llama3",
                },
                "reasoning_model": {
                    "provider_type": "openai_compat",
                    "base_url": "http://127.0.0.1:11434/v1",
                    "api_key": "",
                    "model": "llama3",
                },
            },
        )
        assert r5.status_code == 200
        assert r5.json()["reasoning_model"]["api_key_configured"] is True
        assert app.state.runtime.providers.mode_label() == "live:llama3"

        router: ModelRouter = app.state.runtime.providers

        async def _fake_chat(*args: Any, **kwargs: Any) -> str:
            return '{"impact_score": 8, "direction": "positive", "horizon": "long_term", "analysis_md": "ok"}'

        monkeypatch.setattr(router, "_call_chat", _fake_chat)
        gate = asyncio.run(
            router.gate_event(
                symbol="NVDA", title="t", summary="s", event_type="ticker", kill_switch=""
            )
        )
        assert gate["direction"] == "neutral"
        assert gate["horizon"] == "quarter"

        deep = asyncio.run(
            router.deep_analyze(
                symbol="NVDA",
                event_title="t",
                event_type="ticker",
                context_text="ctx",
                strategy=app.state.runtime.strategies.get("fundamental-core"),
                valuation=None,
                fallback_gate=gate,
            )
        )
        assert deep["direction"] == "neutral"
        assert deep["horizon"] == "quarter"
        # Ensure Signal model accepts output without ValidationError
        Signal(
            signal_id="sig_coerce",
            event_id="evt_1",
            symbol="NVDA",
            strategy_id="fundamental-core",
            impact_score=deep["impact_score"],
            direction=deep["direction"],
            horizon=deep["horizon"],
            summary=deep["summary"],
            analysis_md=deep["analysis_md"],
        )


def test_strategies_slug_dedup_mount_prefix_clone_404_and_script_preview(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("WOMBAT_WATCHER_HOME", str(tmp_path / "home"))
    settings = load_settings(db_path=tmp_path / "strat.db", worker_enabled=False)
    app = create_app(settings)
    with TestClient(app) as client:
        # Non-ASCII strategy names produce distinct deterministic custom-<hash> IDs
        s1 = client.post(
            "/api/plugins/strategies",
            json={"name": "我的自由现金流护城河模型", "triggers": ["macro"], "push_min_impact": 6},
        ).json()
        s2 = client.post(
            "/api/plugins/strategies",
            json={"name": "另一套中文估值框架"},
        ).json()
        assert s1["id"].startswith("custom-")
        assert s2["id"].startswith("custom-")
        assert s1["id"] != s2["id"]

        # Duplicate name deduplicates ID instead of silently overwriting
        s1_dup = client.post(
            "/api/plugins/strategies",
            json={"name": "我的自由现金流护城河模型"},
        ).json()
        assert s1_dup["id"] != s1["id"]

        # PUT omitting triggers and push_min_impact preserves existing values
        updated = client.put(
            f"/api/plugins/strategies/{s1['id']}",
            json={"name": "我的自由现金流护城河模型 v2"},
        )
        assert updated.status_code == 200
        assert updated.json()["triggers"] == ["macro"]
        assert updated.json()["push_min_impact"] == 6

        # Clone missing strategy => 404
        missing_clone = client.post("/api/plugins/strategies/does-not-exist/clone", json={})
        assert missing_clone.status_code == 404

        # External mount prefix collision & intra-mount duplicate names
        base_a = tmp_path / "skills_dir"
        base_b = tmp_path / "skills_dir_other"
        (base_a / "one").mkdir(parents=True)
        (base_a / "two").mkdir(parents=True)
        (base_b / "three").mkdir(parents=True)
        for p in [base_a / "one", base_a / "two", base_b / "three"]:
            (p / "SKILL.md").write_text("---\nname: same-name\ndescription: d\n---\n- check\n", encoding="utf-8")

        m_b = client.post("/api/plugins/strategies/external-mounts", json={"path": str(base_b)}).json()
        assert len(m_b["mounted"]) == 1
        m_a = client.post("/api/plugins/strategies/external-mounts", json={"path": str(base_a)}).json()
        # Must NOT include base_b pack (prefix bug), and must keep BOTH base_a skills
        mounted_paths = [p["path"] for p in m_a["mounted"]]
        assert len(mounted_paths) == 2
        assert all(Path(p).resolve().is_relative_to(base_a.resolve()) for p in mounted_paths)

        # preview_valuation runs custom script ONLY when strategy_id is supplied
        script_dir = settings.user_plugins_dir / "strategies" / s1["id"]
        (script_dir / "valuation.py").write_text(
            "def evaluate(metrics, params):\n    return {'fair_value': 321.45, 'breakdown': {'custom': 1}}\n",
            encoding="utf-8",
        )
        rt = app.state.runtime
        rt.strategies.reload()
        val_spec = {"method": "custom_script", "label": "script", "formula": "1", "enable_custom_script": True}
        pv_default = client.post(
            "/api/plugins/valuation/preview",
            json={"symbol": "NVDA", "valuation": val_spec},
        ).json()
        assert pv_default["fair_value"] == 1.0

        pv_strat = client.post(
            "/api/plugins/valuation/preview",
            json={"symbol": "NVDA", "valuation": val_spec, "strategy_id": s1["id"]},
        ).json()
        assert pv_strat["fair_value"] == 321.45


def test_patch_null_guards_action_validation_and_delete_ticker_cleanup(tmp_path: Path) -> None:
    settings = load_settings(db_path=tmp_path / "val.db", worker_enabled=False)
    app = create_app(settings)
    with TestClient(app) as client:
        # PATCH explicit null on NOT NULL columns => 400/422 (never 500)
        assert client.patch("/api/watchlist/NVDA", json={"thesis": None}).status_code in {400, 422}
        assert client.patch("/api/watchlist/NVDA", json={"name": None}).status_code in {400, 422}
        assert client.patch("/api/macro/cpi", json={"enabled": None}).status_code in {400, 422}

        triggers = client.get("/api/triggers").json()
        tid = triggers[0]["trigger_id"]
        assert client.patch(f"/api/triggers/{tid}", json={"threshold": None}).status_code in {400, 422}
        assert client.patch(f"/api/triggers/{tid}", json={"cooldown_minutes": 0}).status_code in {400, 422}

        # ActionCreateRequest validation
        assert client.post(
            "/api/journal/actions",
            json={"symbol": "NVDA", "action_type": "buy", "price": -10, "shares": 5},
        ).status_code == 422
        assert client.post(
            "/api/journal/actions",
            json={"symbol": "NVDA", "action_type": "buy", "price": 100, "shares": 0},
        ).status_code == 422
        # hold_review permits shares == 0
        hr = client.post(
            "/api/journal/actions",
            json={"symbol": "NVDA", "action_type": "hold_review", "price": 137.4, "shares": 0},
        )
        assert hr.status_code == 200

        # cost_basis=None when adding shares must NOT drag cost basis toward 0
        client.post(
            "/api/watchlist",
            json={"symbol": "TESTX", "name": "TestX", "status": "watching", "shares": 10.0, "cost_basis": None},
        )
        client.post(
            "/api/journal/actions",
            json={"symbol": "TESTX", "action_type": "buy", "price": 50.0, "shares": 10.0, "sync_holding": True},
        )
        tx = client.get("/api/watchlist/TESTX").json()
        assert tx["shares"] == 20.0
        assert tx["cost_basis"] == 50.0

        # Delete ticker cleans up orphaned records and FTS entries
        rt = app.state.runtime
        rt.store.add_thought_note(
            ThoughtNote(note_id="note_del_1", symbol="TESTX", title="DelNote", content="DelTokenXYZ")
        )
        rt.store.add_analysis_fact(
            AnalysisFact(fact_id="fact_del_1", symbol="TESTX", label="DelFact", value_text="DelFactXYZ")
        )
        rt.store.add_chat_message(
            ChatMessage(msg_id="msg_del_1", symbol="TESTX", role="user", content="hello")
        )
        rt.store.insert_raw_event(
            RawEvent(
                event_id="evt_del_1",
                source_id="rss_test",
                event_type="ticker",
                symbols=["TESTX"],
                title="DelEvtXYZ",
                idempotency_key="del:evt:1",
            )
        )
        rt.store.upsert_signal(
            Signal(
                signal_id="sig_del_1",
                event_id="evt_del_1",
                symbol="TESTX",
                strategy_id="fundamental-core",
                impact_score=5,
                summary="DelSigXYZ",
                analysis_md="DelSigXYZ",
            )
        )
        del_res = client.delete("/api/watchlist/TESTX")
        assert del_res.status_code == 200
        assert rt.store.list_signals(symbol="TESTX") == []
        assert rt.store.list_analysis_facts(symbol="TESTX") == []
        assert rt.store.list_thought_notes(symbol="TESTX") == []
        assert rt.store.list_action_entries(symbol="TESTX") == []
        assert rt.store.list_chat_messages(symbol="TESTX") == []
        assert rt.store.get_raw_event("evt_del_1") is None
        assert rt.store.search_fts("DelTokenXYZ", symbol="TESTX") == []
        assert rt.store.search_fts("DelFactXYZ", symbol="TESTX") == []
        assert rt.store.search_fts("DelSigXYZ", symbol="TESTX") == []


# ---------------- Batch C: Pure Live Mode (FRED Sync, Finnhub & Unconfigured Guards) ----------------


def test_fred_csv_parser_and_sync_macro(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.plugins.sources import (
        compute_fred_display_pair,
        match_calendar_event_to_macro_id,
        parse_economic_calendar_events,
    )

    csv_sample = (
        "observation_date,DGS10\n"
        "2026-12-22,4.38\n"
        "2026-12-23,.\n"
        "2026-12-24,4.45\n"
    )
    latest, prev, obs_date = parse_fred_csv(csv_sample)
    assert (latest, prev, obs_date) == ("4.45", "4.38", "2026-12-24")
    assert parse_fred_csv("observation_date,DGS10\n2026-12-23,.\n") == (None, None, None)

    # Investor-readable FRED series transforms
    cpi_series = [(f"2025-{m:02d}-01", 100.0) for m in range(1, 13)] + [
        ("2026-01-01", 103.0),
        ("2026-02-01", 103.5),
    ]
    assert compute_fred_display_pair("cpi", cpi_series) == ("3.50", "3.00", "2026-02-01")
    assert compute_fred_display_pair(
        "nfp", [("2026-10-01", 159000.0), ("2026-11-01", 159150.0), ("2026-12-01", 159335.0)]
    ) == ("+185", "+150", "2026-12-01")
    assert compute_fred_display_pair(
        "initial_jobless_claims", [("2026-12-17", 220000.0), ("2026-12-24", 215000.0)]
    ) == ("215", "220", "2026-12-24")
    assert compute_fred_display_pair(
        "us_gdp", [("2026-04-01", 100.0), ("2026-07-01", 100.5), ("2026-10-01", 101.2)]
    )[0] == "2.8"
    assert compute_fred_display_pair("us10y_yield", [("2026-12-22", 4.38), ("2026-12-24", 4.45)]) == (
        "4.45",
        "4.38",
        "2026-12-24",
    )

    # Public economic calendar parsing & macro_id matching
    assert match_calendar_event_to_macro_id("Core CPI m/m") == "cpi"
    assert match_calendar_event_to_macro_id("FOMC Statement") == "fomc_decision"
    assert match_calendar_event_to_macro_id("ISM Manufacturing PMI") == "ism_pmi"
    cal_parsed = parse_economic_calendar_events(
        [
            {"title": "Bank Holiday", "country": "NZD", "impact": "Holiday", "date": "2026-12-28T10:00:00-05:00"},
            {"title": "Low Impact USD", "country": "USD", "impact": "Low", "date": "2026-12-28T10:00:00-05:00"},
            {"title": "Natural Gas Storage", "country": "USD", "impact": "Low", "date": "2026-12-31T10:30:00-05:00"},
            {
                "title": "Unemployment Claims",
                "country": "USD",
                "impact": "Low",
                "date": "2099-01-15T08:30:00-05:00",
                "forecast": "189K",
                "previous": "181K",
            },
            {
                "title": "CPI y/y",
                "country": "USD",
                "impact": "High",
                "date": "2099-01-14T08:30:00-05:00",
                "forecast": "2.7%",
                "previous": "2.8%",
            },
            {
                "title": "CPI y/y",
                "country": "USD",
                "impact": "High",
                "date": "2099-01-14T08:30:00-05:00",
                "forecast": "2.7%",
                "previous": "2.8%",
            },
        ]
    )
    assert len(cal_parsed) == 2
    by_id = {c["macro_id"]: c for c in cal_parsed}
    assert by_id["cpi"]["forecast"] == "2.7%"
    assert by_id["initial_jobless_claims"]["forecast"] == "189K"

    settings = load_settings(db_path=tmp_path / "fred.db", worker_enabled=False)
    app = create_app(settings)
    with TestClient(app) as client:
        rt = app.state.runtime

        async def _fake_fred(
            macro_id: str, series_id: str, timeout: float = 10.0
        ) -> tuple[str | None, str | None, str | None]:
            if series_id == "DGS10":
                return "4.45", "4.38", "2026-12-24"
            return None, None, None

        async def _fake_cal(timeout: float = 10.0) -> tuple[list[dict[str, Any]], list[str]]:
            return cal_parsed, []

        monkeypatch.setattr(rt.sources, "fetch_fred_transformed", _fake_fred)
        monkeypatch.setattr(rt.sources, "fetch_economic_calendar", _fake_cal)

        res = client.post("/api/macro/sync")
        assert res.status_code == 200
        body = res.json()
        assert body["updated"] == 1
        assert body["calendar_events"] == 2

        dgs10 = rt.store.get_macro_subscription("us10y_yield")
        assert dgs10 is not None
        assert dgs10.actual_value == "4.45"
        assert dgs10.previous_value == "4.38"

        cpi = rt.store.get_macro_subscription("cpi")
        assert cpi is not None
        assert cpi.consensus_value == "2.7%"
        assert cpi.next_release_at is not None and cpi.next_release_at.startswith("2099-01-14")

        claims = rt.store.get_macro_subscription("initial_jobless_claims")
        assert claims is not None
        assert claims.consensus_value == "189K"

        cal_resp = client.get("/api/macro/calendar")
        assert cal_resp.status_code == 200
        assert len(cal_resp.json()) == 2


def test_finnhub_metrics_extraction_and_masked_source_api_key(tmp_path: Path) -> None:
    metrics = extract_finnhub_metrics(
        {
            "epsTTM": 6.25,
            "freeCashFlowPerShareTTM": 5.4,
            "bookValuePerShareQuarterly": 22.1,
            "peTTM": 28.4,
            "roeTTM": 31.5,  # percentage form -> normalized to 0.315
            "revenueGrowthTTMYoy": 14.2,
            "netProfitMarginTTM": 26.8,
        }
    )
    assert metrics["eps"] == 6.25
    assert metrics["fcf_per_share"] == 5.4
    assert metrics["bvps"] == 22.1
    assert metrics["roe"] == 0.315
    assert metrics["revenue_growth"] == 0.142
    assert metrics["net_margin"] == 0.268

    # pfcfShareTTM is a multiple, NOT $/share -> derive price / pfcf only when current_price > 0
    derived = extract_finnhub_metrics(
        {"pfcfShareTTM": 25.0, "roeTTM": 1.5, "revenueGrowthTTMYoy": 1.2, "netProfitMarginTTM": -0.5},
        current_price=150.0,
    )
    assert derived["fcf_per_share"] == 6.0
    assert derived["roe"] == 0.015
    assert derived["revenue_growth"] == 0.012
    assert derived["net_margin"] == -0.005

    no_price = extract_finnhub_metrics({"pfcfShareTTM": 25.0})
    assert "fcf_per_share" not in no_price
    bad_pfcf = extract_finnhub_metrics({"pfcfShareTTM": -10.0}, current_price=150.0)
    assert "fcf_per_share" not in bad_pfcf

    settings = load_settings(db_path=tmp_path / "fh.db", worker_enabled=False)
    app = create_app(settings)
    with TestClient(app) as client:
        # Save real Finnhub key -> public API masks it
        upd = client.patch(
            "/api/plugins/sources/finnhub",
            json={"enabled": True, "config": {"api_key": "finnhub_secret_token_999"}},
        )
        assert upd.status_code == 200
        assert upd.json()["config"]["api_key"] == "fin...999"

        # Toggling enabled later without touching key must preserve stored secret
        tog = client.patch("/api/plugins/sources/finnhub", json={"enabled": False})
        assert tog.status_code == 200
        raw_fh = next(c for c in app.state.runtime.sources.list_configs() if c.source_id == "finnhub")
        assert raw_fh.config["api_key"] == "finnhub_secret_token_999"


def test_unconfigured_ingest_and_price_trigger_do_not_fail_queue(tmp_path: Path) -> None:
    settings = load_settings(db_path=tmp_path / "unconf_q.db", worker_enabled=False)
    rt = create_runtime(settings)
    try:
        assert rt.providers.is_reasoning_configured() is False

        # High-impact filing event while LLM is unconfigured saves visible signal without failing retries
        ev = RawEvent(
            event_id="evt_raw_filing",
            source_id="sec_edgar",
            event_type="filing",
            symbols=["NVDA"],
            title="[SEC 8-K] NVDA filed 8-K",
            summary="Official SEC 8-K",
            idempotency_key="unconf:nvda:8k",
        )
        rt.store.insert_raw_event(ev)
        rt.store.enqueue_job(
            "ingest_event",
            {"event_id": ev.event_id, "symbol": "NVDA"},
            idempotency_key="ingest:evt_raw_filing:NVDA",
        )

        # Live price trigger while LLM is unconfigured still persists signal + fires desktop alert
        nvda = rt.store.get_ticker("NVDA")
        assert nvda is not None
        nvda.last_price = 120.0
        nvda.prev_close = 100.0
        nvda.intraday_change_pct = 20.0
        rt.store.upsert_ticker(nvda)
        assert rt.sentinel.evaluate_triggers_for_symbol("NVDA") >= 1

        processed = asyncio.run(rt.sentinel.drain_queue(limit=10))
        assert processed == 2
        stats = rt.store.queue_stats()
        assert stats["failed"] == 0
        assert stats["pending"] == 0

        sigs = rt.store.list_signals(symbol="NVDA")
        assert len(sigs) == 2
        alerts = rt.notifiers.drain_desktop_alerts()
        assert any(a.symbol == "NVDA" for a in alerts)
    finally:
        rt.store.close()


def test_position_auto_status_realized_pnl_and_portfolio_weights(tmp_path: Path) -> None:
    import sqlite3

    # Verify seamless v1 -> v2 SQLite migration when realized_pnl column is missing
    legacy_db = tmp_path / "legacy.db"
    conn = sqlite3.connect(str(legacy_db))
    conn.execute(
        """
        CREATE TABLE tickers (
            symbol TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'watching',
            sector TEXT NOT NULL DEFAULT '',
            default_strategy_id TEXT NOT NULL DEFAULT 'fundamental-core',
            cost_basis REAL,
            shares REAL,
            target_weight_pct REAL,
            thesis TEXT NOT NULL DEFAULT '',
            kill_switch TEXT NOT NULL DEFAULT '',
            metrics_json TEXT NOT NULL DEFAULT '{}',
            last_price REAL,
            prev_close REAL,
            intraday_change_pct REAL,
            price_updated_at TEXT,
            updated_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        "INSERT INTO tickers (symbol, name, updated_at) VALUES ('NVDA', 'NVIDIA', '2026-01-01T00:00:00+00:00')"
    )
    conn.commit()
    conn.close()
    migrated_store = SQLiteStore(legacy_db)
    try:
        migrated_nvda = migrated_store.get_ticker("NVDA")
        assert migrated_nvda is not None
        assert migrated_nvda.realized_pnl == 0.0
    finally:
        migrated_store.close()

    settings = load_settings(db_path=tmp_path / "pos.db", worker_enabled=False)
    app = create_app(settings)
    with TestClient(app) as client:
        # 1. Updating shares + cost_basis WITHOUT status auto-promotes to holding and computes cost_value even without price
        r1 = client.patch("/api/watchlist/NVDA", json={"shares": 50, "cost_basis": 100.0})
        assert r1.status_code == 200
        d1 = r1.json()
        assert d1["status"] == "holding"
        assert d1["position_stats"]["cost_value"] == 5000.0
        assert d1["position_stats"]["market_value"] is None
        assert d1["position_stats"]["weight_pct"] == 100.0

        # 2. Add a second holding and set live prices -> weights & unrealized P&L reflect both
        client.patch("/api/watchlist/NVDA", json={"last_price": 120.0})  # MV 6000, cost 5000, unrealized +1000
        client.patch("/api/watchlist/GOOGL", json={"shares": 20, "cost_basis": 150.0, "last_price": 200.0})  # MV 4000, cost 3000, unrealized +1000
        wl = client.get("/api/watchlist").json()
        nvda = next(t for t in wl if t["symbol"] == "NVDA")
        googl = next(t for t in wl if t["symbol"] == "GOOGL")
        assert nvda["position_stats"]["market_value"] == 6000.0
        assert nvda["position_stats"]["unrealized_pnl"] == 1000.0
        assert nvda["position_stats"]["return_pct"] == 20.0
        assert nvda["position_stats"]["weight_pct"] == 60.0
        assert googl["position_stats"]["weight_pct"] == 40.0

        # 3. Trim 20 NVDA @ $130 -> auto-adds (130-100)*20 = +600 realized P&L
        trim_res = client.post(
            "/api/journal/actions",
            json={
                "symbol": "NVDA",
                "action_type": "trim",
                "price": 130.0,
                "shares": 20,
                "rationale": "Take partial profit",
                "sync_holding": True,
            },
        )
        assert trim_res.status_code == 200
        nvda2 = client.get("/api/watchlist/NVDA").json()
        assert nvda2["shares"] == 30.0
        assert nvda2["realized_pnl"] == 600.0
        assert nvda2["position_stats"]["unrealized_pnl"] == 600.0  # 30 * (120 - 100)
        assert nvda2["position_stats"]["total_pnl"] == 1200.0

        # 4. Sell remaining 30 NVDA @ $90 -> realized delta -300 -> net realized +300, status watching, realized preserved
        sell_res = client.post(
            "/api/journal/actions",
            json={
                "symbol": "NVDA",
                "action_type": "sell",
                "price": 90.0,
                "shares": 30,
                "rationale": "Exit rest",
                "sync_holding": True,
            },
        )
        assert sell_res.status_code == 200
        nvda3 = client.get("/api/watchlist/NVDA").json()
        assert nvda3["status"] == "watching"
        assert nvda3["shares"] == 0.0
        assert nvda3["realized_pnl"] == 300.0
        assert nvda3["position_stats"]["total_pnl"] == 300.0

        # 5. Manual correction of realized_pnl (including negative loss) & clearing shares works cleanly
        r_fix = client.patch("/api/watchlist/NVDA", json={"realized_pnl": -250.5})
        assert r_fix.status_code == 200
        assert r_fix.json()["realized_pnl"] == -250.5
        r_clear = client.patch("/api/watchlist/GOOGL", json={"shares": None, "cost_basis": None})
        assert r_clear.status_code == 200
        assert r_clear.json()["status"] == "watching"


def test_pluggable_quote_providers_custom_dropin_and_sse_broadcast(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace
    from app.plugins.quotes import IbkrGatewayQuoteProvider, parse_yahoo_chart_payload

    # 1. Yahoo pre/post-market chart parser
    yahoo_post_payload = {
        "chart": {
            "result": [
                {
                    "meta": {
                        "regularMarketPrice": 130.0,
                        "chartPreviousClose": 125.0,
                        "regularMarketTime": 1000,
                        "currentTradingPeriod": {
                            "pre": {"start": 100, "end": 500},
                            "regular": {"start": 500, "end": 1000},
                            "post": {"start": 1000, "end": 1500},
                        },
                    },
                    "timestamp": [990, 1050, 1100],
                    "indicators": {"quote": [{"close": [130.0, 132.5, 134.0]}]},
                }
            ]
        }
    }
    tick_post = parse_yahoo_chart_payload("NVDA", yahoo_post_payload, now_ts=1200)
    assert tick_post is not None
    assert tick_post.market_state == "POST"
    assert tick_post.price == 134.0
    assert tick_post.prev_close == 125.0
    assert tick_post.intraday_change_pct == 7.2

    # 2. IBKR ticker extraction (read-only market data tick parsing)
    fake_ib_tk = SimpleNamespace(last=142.5, close=140.0, bid=142.4, ask=142.6, marketPrice=lambda: 142.5)
    ib_tick = IbkrGatewayQuoteProvider._ticker_to_quote("NVDA", fake_ib_tk)
    assert ib_tick is not None
    assert ib_tick.price == 142.5
    assert ib_tick.prev_close == 140.0
    assert ib_tick.source == "ibkr_gateway"

    # 3. Custom drop-in quote plugin in data/plugins/quotes/*.py + API switch + SSE pub-sub
    monkeypatch.setenv("WOMBAT_WATCHER_HOME", str(tmp_path / "home"))
    settings = load_settings(db_path=tmp_path / "quotes.db", worker_enabled=False)
    app = create_app(settings)
    with TestClient(app) as client:
        # Built-in providers listed; invalid IBKR port rejected
        q_list = client.get("/api/plugins/quotes").json()
        pids = {p["provider_id"] for p in q_list["providers"]}
        assert {"yahoo", "ibkr_gateway"}.issubset(pids)
        assert client.put("/api/plugins/quotes", json={"configs": {"ibkr_gateway": {"port": 99999}}}).status_code == 400
        assert client.put("/api/plugins/quotes", json={"configs": {"ibkr_gateway": {"port": 4001, "client_id": 27}}}).status_code == 200

        # Drop in a custom 1-function quote plugin
        custom_file = settings.user_plugins_dir / "quotes" / "my_broker.py"
        custom_file.write_text(
            'PROVIDER_ID = "my_broker"\n'
            'PROVIDER_NAME = "My Broker Feed"\n'
            'async def fetch_quotes(symbols, config):\n'
            '    return {s: {"price": 150.0, "prev_close": 125.0, "market_state": "REGULAR"} for s in symbols}\n',
            encoding="utf-8",
        )
        reloaded = client.post("/api/plugins/quotes/reload").json()
        assert any(p["provider_id"] == "my_broker" and p["is_custom"] for p in reloaded["providers"])

        # Switch active provider to custom plugin & test connection
        sw = client.put("/api/plugins/quotes", json={"active_provider": "my_broker"})
        assert sw.status_code == 200
        assert sw.json()["active_provider"] == "my_broker"
        tested = client.post("/api/plugins/quotes/test").json()
        assert tested["ok"] is True
        assert "150.00" in tested["message"]

        # Refresh quotes updates DB AND pushes real-time quote event (including manual valuation) to SSE subscribers
        assert client.patch("/api/watchlist/NVDA", json={"metrics": {"target_fair_value": 280.0}}).status_code == 200
        rt = app.state.runtime
        sub_q = rt.sentinel.subscribe_quotes()
        try:
            ref = client.post("/api/watchlist/refresh-quotes").json()
            assert ref["provider_id"] == "my_broker"
            assert ref["updated"] == 6
            nvda = client.get("/api/watchlist/NVDA").json()
            assert nvda["last_price"] == 150.0
            assert nvda["intraday_change_pct"] == 20.0

            events_seen = []
            while not sub_q.empty():
                events_seen.append(sub_q.get_nowait())
            nvda_evt = next(
                (e for e in events_seen if e["event"] == "quote" and e["data"]["symbol"] == "NVDA" and e["data"]["price"] == 150.0),
                None,
            )
            assert nvda_evt is not None
            assert nvda_evt["data"]["valuation"] is not None
            assert nvda_evt["data"]["valuation"]["fair_value"] == 280.0
            assert nvda_evt["data"]["valuation"]["margin_of_safety_pct"] == round(((280.0 - 150.0) / 280.0) * 100.0, 2)
        finally:
            rt.sentinel.unsubscribe_quotes(sub_q)


def test_news_cross_source_dedup_and_sse_signal_broadcast(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    enable_stub_llm: Callable[[AppRuntime], None],
) -> None:
    from app.plugins.sources import canonicalize_url, is_duplicate_event, normalize_news_title

    # 1. URL canonicalization strips tracking params and fragments
    assert canonicalize_url("https://www.reuters.com/tech/nvda-ai/?utm_source=x&guccounter=1#top") == canonicalize_url(
        "https://reuters.com/tech/nvda-ai"
    )

    # 2. Title normalization strips trailing publisher attributions
    assert normalize_news_title(
        "Nvidia launches next-gen AI platform - Reuters"
    ) == normalize_news_title("Nvidia launches next-gen AI platform | Yahoo Finance")

    # 3. is_duplicate_event catches URL match, exact normalized title, fuzzy Jaccard match, and same-day SEC Form 4 dup
    base_ev = RawEvent(
        event_id="evt_base",
        source_id="rss_yahoo",
        event_type="ticker",
        symbols=["NVDA"],
        title="Nvidia launches Blackwell Ultra AI chips for cloud data centers",
        url="https://example.com/news/nvda-blackwell?utm_source=rss",
        idempotency_key="d:1",
    )
    same_url = RawEvent(
        event_id="evt_url",
        source_id="rss_google_news",
        event_type="ticker",
        symbols=["NVDA"],
        title="Completely different headline text",
        url="https://www.example.com/news/nvda-blackwell/#sec",
        idempotency_key="d:2",
    )
    same_title = RawEvent(
        event_id="evt_title",
        source_id="rss_cnbc",
        event_type="ticker",
        symbols=["NVDA"],
        title="Nvidia launches Blackwell Ultra AI chips for cloud data centers - CNBC",
        url="https://cnbc.com/other-url",
        idempotency_key="d:3",
    )
    fuzzy_dup = RawEvent(
        event_id="evt_fuzzy",
        source_id="finnhub",
        event_type="ticker",
        symbols=["NVDA"],
        title="Nvidia launches Blackwell Ultra AI chips for cloud data center customers",
        url="https://finnhub.io/other-url",
        idempotency_key="d:4",
    )
    distinct_ev = RawEvent(
        event_id="evt_distinct",
        source_id="rss_yahoo",
        event_type="ticker",
        symbols=["GOOGL"],
        title="Alphabet cloud operating margin hits record quarter",
        url="https://example.com/news/googl-cloud",
        idempotency_key="d:5",
    )
    assert is_duplicate_event(same_url, [base_ev]) is base_ev
    assert is_duplicate_event(same_title, [base_ev]) is base_ev
    assert is_duplicate_event(fuzzy_dup, [base_ev]) is base_ev
    assert is_duplicate_event(distinct_ev, [base_ev]) is None

    sec_a = RawEvent(
        event_id="evt_sec_a",
        source_id="sec_edgar",
        event_type="filing",
        symbols=["MSFT"],
        title="[SEC 4] MSFT filed 4 (2026-12-15)",
        url="https://sec.gov/a",
        idempotency_key="sec:a",
    )
    sec_b = RawEvent(
        event_id="evt_sec_b",
        source_id="sec_edgar",
        event_type="filing",
        symbols=["MSFT"],
        title="[SEC 4] MSFT filed 4 (2026-12-15)",
        url="https://sec.gov/b",
        idempotency_key="sec:b",
    )
    assert is_duplicate_event(sec_b, [sec_a]) is sec_a

    # 4. End-to-end scan_sources() deduplicates across Yahoo/Google/Finnhub, skips empty-symbol events, and broadcasts SSE signal
    settings = load_settings(db_path=tmp_path / "dedup_scan.db", worker_enabled=False)
    rt = create_runtime(settings)
    try:
        enable_stub_llm(rt)
        empty_sym_ev = RawEvent(
            event_id="evt_empty_sym",
            source_id="rss_cnbc",
            event_type="industry",
            symbols=[],
            title="Unrelated retail headline without tracked tickers",
            url="https://cnbc.com/unrelated",
            idempotency_key="cnbc:unrel",
        )

        async def _fake_rss() -> tuple[list[RawEvent], list[str]]:
            return [base_ev, same_title, empty_sym_ev], []

        async def _fake_sec() -> tuple[list[RawEvent], list[str]]:
            return [], []

        async def _fake_fh() -> tuple[list[RawEvent], dict[str, dict[str, float]], list[str]]:
            return [fuzzy_dup], {}, []

        monkeypatch.setattr(rt.sources, "fetch_rss_events", _fake_rss)
        monkeypatch.setattr(rt.sources, "fetch_sec_edgar_events", _fake_sec)
        monkeypatch.setattr(rt.sources, "fetch_finnhub_news_and_metrics", _fake_fh)

        sub_q = rt.sentinel.subscribe_quotes()
        try:
            res = asyncio.run(rt.sentinel.scan_sources(drain_immediately=True))
            assert res["inserted_events"] == 1
            assert res["deduped_events"] == 2
            assert res["queued_jobs"] == 1  # empty-symbol event skipped

            sse_events = []
            while not sub_q.empty():
                sse_events.append(sub_q.get_nowait())
            assert any(e["event"] == "signal" and e["data"]["symbol"] == "NVDA" for e in sse_events)
        finally:
            rt.sentinel.unsubscribe_quotes(sub_q)
    finally:
        rt.store.close()


def test_ibkr_connect_fallback_on_error_326() -> None:
    from app.plugins.quotes import _connect_ib_with_fallback

    class _FakeEvent:
        def __init__(self) -> None:
            self._handlers: list[Any] = []

        def __iadd__(self, fn: Any) -> "_FakeEvent":
            self._handlers.append(fn)
            return self

        def __isub__(self, fn: Any) -> "_FakeEvent":
            self._handlers = [h for h in self._handlers if h is not fn]
            return self

        def emit(self, *args: Any) -> None:
            for h in list(self._handlers):
                h(*args)

    attempts: list[int] = []

    class _FakeIB326:
        def __init__(self) -> None:
            self.errorEvent = _FakeEvent()
            self._connected = False

        async def connectAsync(
            self, host: str, port: int, clientId: int, readonly: bool, timeout: float
        ) -> None:
            attempts.append(clientId)
            assert readonly is True
            if clientId == 27:
                self.errorEvent.emit(0, 326, "Unable to connect as the client id is already in use.", None)
                raise TimeoutError("timed out")
            self._connected = True

        def isConnected(self) -> bool:
            return self._connected

        def disconnect(self) -> None:
            self._connected = False

    ib_ok, active_cid = asyncio.run(
        _connect_ib_with_fallback(_FakeIB326, "127.0.0.1", 4001, [27, 28, 29])
    )
    assert active_cid == 28
    assert attempts == [27, 28]
    assert ib_ok.isConnected() is True

    refused_calls = 0

    class _FakeIBRefused:
        def __init__(self) -> None:
            self.errorEvent = _FakeEvent()

        async def connectAsync(
            self, host: str, port: int, clientId: int, readonly: bool, timeout: float
        ) -> None:
            nonlocal refused_calls
            refused_calls += 1
            raise ConnectionRefusedError("connection refused")

        def isConnected(self) -> bool:
            return False

        def disconnect(self) -> None:
            pass

    with pytest.raises(ConnectionRefusedError):
        asyncio.run(_connect_ib_with_fallback(_FakeIBRefused, "127.0.0.1", 4001, [27, 28, 29]))
    assert refused_calls == 1


def test_trade_ledger_oversell_guard_undo_and_legacy_backfill(tmp_path: Path) -> None:
    settings = load_settings(db_path=tmp_path / "ledger.db", worker_enabled=False)
    app = create_app(settings)
    with TestClient(app) as client:
        # Fresh ticker with no position
        assert client.post(
            "/api/watchlist",
            json={"symbol": "AAPL", "name": "Apple", "last_price": 150.0},
        ).status_code == 200

        # 1. Oversell on empty position -> 422
        ov0 = client.post(
            "/api/journal/actions",
            json={"symbol": "AAPL", "action_type": "sell", "price": 150.0, "shares": 5, "sync_holding": True},
        )
        assert ov0.status_code == 422

        # 2. Buy 10 @ 100 -> holding 10 @ 100
        b1 = client.post(
            "/api/journal/actions",
            json={"symbol": "AAPL", "action_type": "buy", "price": 100.0, "shares": 10, "sync_holding": True},
        )
        assert b1.status_code == 200
        b1_id = b1.json()["action_id"]
        a1 = client.get("/api/watchlist/AAPL").json()
        assert a1["status"] == "holding"
        assert a1["shares"] == 10.0
        assert a1["cost_basis"] == 100.0
        assert a1["realized_pnl"] == 0.0

        # 3. Add 10 @ 140 -> weighted avg 120, shares 20
        b2 = client.post(
            "/api/journal/actions",
            json={"symbol": "AAPL", "action_type": "add", "price": 140.0, "shares": 10, "sync_holding": True},
        )
        assert b2.status_code == 200
        b2_id = b2.json()["action_id"]
        a2 = client.get("/api/watchlist/AAPL").json()
        assert a2["shares"] == 20.0
        assert a2["cost_basis"] == 120.0

        # 4. Oversell 25 > 20 -> 422, position untouched
        ov1 = client.post(
            "/api/journal/actions",
            json={"symbol": "AAPL", "action_type": "sell", "price": 150.0, "shares": 25, "sync_holding": True},
        )
        assert ov1.status_code == 422
        assert client.get("/api/watchlist/AAPL").json()["shares"] == 20.0

        # 5. Sell 5 @ 150 -> realized (150 - 120) * 5 = +150, remaining 15 @ 120
        s1 = client.post(
            "/api/journal/actions",
            json={"symbol": "AAPL", "action_type": "sell", "price": 150.0, "shares": 5, "sync_holding": True},
        )
        assert s1.status_code == 200
        s1_id = s1.json()["action_id"]
        a3 = client.get("/api/watchlist/AAPL").json()
        assert a3["shares"] == 15.0
        assert a3["cost_basis"] == 120.0
        assert a3["realized_pnl"] == 150.0

        # 6. Undo sell -> reverts realized P&L to 0, restores shares to 20
        assert client.delete(f"/api/journal/actions/{s1_id}").status_code == 200
        a4 = client.get("/api/watchlist/AAPL").json()
        assert a4["shares"] == 20.0
        assert a4["cost_basis"] == 120.0
        assert a4["realized_pnl"] == 0.0

        # 7. Undo add -> reverts avg cost to 100 and shares to 10
        assert client.delete(f"/api/journal/actions/{b2_id}").status_code == 200
        a5 = client.get("/api/watchlist/AAPL").json()
        assert a5["shares"] == 10.0
        assert a5["cost_basis"] == 100.0

        # 8. Undo buy -> watching, shares None, cost_basis None
        assert client.delete(f"/api/journal/actions/{b1_id}").status_code == 200
        a6 = client.get("/api/watchlist/AAPL").json()
        assert a6["status"] == "watching"
        assert a6["shares"] is None
        assert a6["cost_basis"] is None
        assert a6["realized_pnl"] == 0.0

        # 9. Deleting unknown action -> 404
        assert client.delete("/api/journal/actions/act_missing").status_code == 404

        # 10. Legacy holding (PATCH without prior actions) snapshots opening buy before logging new buy
        assert client.patch("/api/watchlist/NVDA", json={"shares": 50, "cost_basis": 100.0}).status_code == 200
        nb = client.post(
            "/api/journal/actions",
            json={"symbol": "NVDA", "action_type": "buy", "price": 150.0, "shares": 50, "sync_holding": True},
        )
        assert nb.status_code == 200
        nb_id = nb.json()["action_id"]
        nvda_mid = client.get("/api/watchlist/NVDA").json()
        assert nvda_mid["shares"] == 100.0
        assert nvda_mid["cost_basis"] == 125.0

        # Undo new buy -> preserves original 50 @ 100 opening position!
        assert client.delete(f"/api/journal/actions/{nb_id}").status_code == 200
        nvda_back = client.get("/api/watchlist/NVDA").json()
        assert nvda_back["status"] == "holding"
        assert nvda_back["shares"] == 50.0
        assert nvda_back["cost_basis"] == 100.0
        nvda_acts = client.get("/api/journal/actions?symbol=NVDA").json()
        assert len(nvda_acts) == 1
        assert nvda_acts[0]["rationale"] == "Initial position"


def test_symbol_lookup_and_autofill_on_add_ticker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.plugins.sources import parse_yahoo_symbol_lookup

    # 1. Yahoo exact match parser (equity, ETF fallback, no match)
    eq = parse_yahoo_symbol_lookup(
        "AAPL",
        {
            "quotes": [
                {"symbol": "AAPU", "longname": "Wrong ETF", "quoteType": "ETF"},
                {
                    "symbol": "AAPL",
                    "longname": "Apple Inc.",
                    "sectorDisp": "Technology",
                    "quoteType": "EQUITY",
                },
            ]
        },
    )
    assert eq == {"name": "Apple Inc.", "sector": "Technology"}

    etf = parse_yahoo_symbol_lookup(
        "QQQ",
        {"quotes": [{"symbol": "QQQ", "shortname": "Invesco QQQ Trust", "quoteType": "ETF"}]},
    )
    assert etf == {"name": "Invesco QQQ Trust", "sector": "ETF"}

    miss = parse_yahoo_symbol_lookup(
        "ZZZ",
        {"quotes": [{"symbol": "AAPL", "longname": "Apple Inc."}]},
    )
    assert miss == {"name": "", "sector": ""}

    # 2. Lookup endpoint + auto-fill on symbol-only POST without overwriting explicit inputs
    settings = load_settings(db_path=tmp_path / "lookup.db", worker_enabled=False)
    app = create_app(settings)
    with TestClient(app) as client:
        async def _fake_lookup(symbol: str, timeout: float = 4.0) -> dict[str, Any]:
            if symbol.upper() == "AAPL":
                return {
                    "symbol": "AAPL",
                    "name": "Apple Inc.",
                    "sector": "Technology",
                    "found": True,
                    "source": "yahoo",
                }
            return {"symbol": symbol.upper(), "name": "", "sector": "", "found": False, "source": None}

        monkeypatch.setattr(app.state.runtime.sources, "lookup_symbol_profile", _fake_lookup)

        lu = client.get("/api/watchlist/lookup/AAPL")
        assert lu.status_code == 200
        assert lu.json()["name"] == "Apple Inc."
        assert lu.json()["sector"] == "Technology"

        created = client.post("/api/watchlist", json={"symbol": "AAPL"})
        assert created.status_code == 200
        assert created.json()["name"] == "Apple Inc."
        assert created.json()["sector"] == "Technology"

        explicit = client.post(
            "/api/watchlist",
            json={"symbol": "TSM", "name": "TSMC Custom", "sector": "Foundry", "auto_fill": False},
        )
        assert explicit.status_code == 200
        assert explicit.json()["name"] == "TSMC Custom"
        assert explicit.json()["sector"] == "Foundry"


def test_custom_watchlist_categories_and_v3_migration(tmp_path: Path) -> None:
    import sqlite3

    # 1. Legacy v2 DB missing `category` column migrates cleanly to v3
    legacy_db = tmp_path / "legacy_v2.db"
    conn = sqlite3.connect(str(legacy_db))
    conn.executescript(
        """
        CREATE TABLE tickers (
            symbol TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'watching',
            sector TEXT NOT NULL DEFAULT '',
            default_strategy_id TEXT NOT NULL DEFAULT 'fundamental-core',
            cost_basis REAL,
            shares REAL,
            realized_pnl REAL NOT NULL DEFAULT 0.0,
            target_weight_pct REAL,
            thesis TEXT NOT NULL DEFAULT '',
            kill_switch TEXT NOT NULL DEFAULT '',
            metrics_json TEXT NOT NULL DEFAULT '{}',
            last_price REAL,
            prev_close REAL,
            intraday_change_pct REAL,
            price_updated_at TEXT,
            updated_at TEXT NOT NULL
        );
        INSERT INTO tickers (symbol, name, updated_at) VALUES ('NVDA', 'NVIDIA', '2026-01-01T00:00:00+00:00');
        """
    )
    conn.commit()
    conn.close()
    migrated = SQLiteStore(legacy_db)
    try:
        tk = migrated.get_ticker("NVDA")
        assert tk is not None
        assert tk.category == ""
    finally:
        migrated.close()

    # 2. Category CRUD + assign + delete keeps tickers and moves them to uncategorized
    settings = load_settings(db_path=tmp_path / "cats.db", worker_enabled=False)
    app = create_app(settings)
    with TestClient(app) as client:
        assert client.post("/api/watchlist/categories", json={"name": "  "}).status_code == 422

        c1 = client.post("/api/watchlist/categories", json={"name": "AI Core"})
        assert c1.status_code == 200
        assert "AI Core" in c1.json()["categories"]

        c2 = client.post("/api/watchlist/categories", json={"name": "Fintech"})
        assert c2.status_code == 200
        assert client.get("/api/watchlist/categories").json()["categories"] == ["AI Core", "Fintech"]

        # Create ticker directly inside a category
        add = client.post(
            "/api/watchlist",
            json={"symbol": "AVGO", "name": "Broadcom", "sector": "Technology", "category": "AI Core"},
        )
        assert add.status_code == 200
        assert add.json()["category"] == "AI Core"
        assert add.json()["sector"] == "Technology"

        # Move existing ticker between categories via PATCH
        mv = client.patch("/api/watchlist/NVDA", json={"category": "AI Core"})
        assert mv.status_code == 200
        assert mv.json()["category"] == "AI Core"

        # Delete category -> keeps AVGO & NVDA and resets category to ""
        dl = client.delete("/api/watchlist/categories/AI Core")
        assert dl.status_code == 200
        assert "AI Core" not in dl.json()["categories"]
        assert client.get("/api/watchlist/AVGO").json()["category"] == ""
        assert client.get("/api/watchlist/NVDA").json()["category"] == ""


def test_ticker_news_enabled_toggle_and_v4_migration(tmp_path: Path) -> None:
    import sqlite3

    # 1. Legacy v3 DB missing `news_enabled` migrates cleanly with default True
    legacy_db = tmp_path / "legacy_v3.db"
    conn = sqlite3.connect(str(legacy_db))
    conn.executescript(
        """
        CREATE TABLE tickers (
            symbol TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'watching',
            sector TEXT NOT NULL DEFAULT '',
            category TEXT NOT NULL DEFAULT '',
            default_strategy_id TEXT NOT NULL DEFAULT 'fundamental-core',
            cost_basis REAL,
            shares REAL,
            realized_pnl REAL NOT NULL DEFAULT 0.0,
            target_weight_pct REAL,
            thesis TEXT NOT NULL DEFAULT '',
            kill_switch TEXT NOT NULL DEFAULT '',
            metrics_json TEXT NOT NULL DEFAULT '{}',
            last_price REAL,
            prev_close REAL,
            intraday_change_pct REAL,
            price_updated_at TEXT,
            updated_at TEXT NOT NULL
        );
        INSERT INTO tickers (symbol, name, updated_at) VALUES ('NVDA', 'NVIDIA', '2026-01-01T00:00:00+00:00');
        """
    )
    conn.commit()
    conn.close()
    migrated = SQLiteStore(legacy_db)
    try:
        tk = migrated.get_ticker("NVDA")
        assert tk is not None
        assert tk.news_enabled is True
    finally:
        migrated.close()

    # 2. Muted ticker is excluded from _match_symbols_and_industries (even via entity_links)
    settings = load_settings(db_path=tmp_path / "mute.db", worker_enabled=False)
    app = create_app(settings)
    with TestClient(app) as client:
        rt = app.state.runtime
        assert client.patch("/api/watchlist/NVDA", json={"news_enabled": False}).status_code == 200
        assert client.get("/api/watchlist/NVDA").json()["news_enabled"] is False
        assert client.patch("/api/watchlist/NVDA", json={"news_enabled": None}).status_code == 422

        # Direct symbol mention and peer link (MSFT -> NVDA) must NOT re-add muted NVDA
        syms, _ = rt.sources._match_symbols_and_industries("NVDA and TSM surge on AI demand", ["NVDA"])
        assert "NVDA" not in syms
        assert all(t.symbol != "NVDA" for t in rt.sources._news_tickers())

        # Re-enabling restores news matching
        assert client.patch("/api/watchlist/NVDA", json={"news_enabled": True}).status_code == 200
        syms2, _ = rt.sources._match_symbols_and_industries("NVDA surges on AI demand", ["NVDA"])
        assert "NVDA" in syms2


def test_manual_only_ai_default_skips_background_llm_calls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json

    settings = load_settings(db_path=tmp_path / "manual_ai.db", worker_enabled=False)
    app = create_app(settings)
    with TestClient(app) as client:
        rt = app.state.runtime
        assert rt.providers.get_config().auto_analyze is False
        rt.providers.update_config(
            {
                "fast_model": {
                    "provider_type": "openai_compat",
                    "base_url": "http://127.0.0.1:11434/v1",
                    "api_key": "",
                    "model": "fast-test",
                },
                "reasoning_model": {
                    "provider_type": "openai_compat",
                    "base_url": "http://127.0.0.1:11434/v1",
                    "api_key": "",
                    "model": "reason-test",
                },
            }
        )
        llm_calls = 0

        async def counting_chat(tier: Any, system_prompt: str, user_prompt: str, temperature: float = 0.2) -> str:
            nonlocal llm_calls
            llm_calls += 1
            return json.dumps(
                {
                    "impact_score": 8,
                    "direction": "bullish",
                    "horizon": "quarter",
                    "transmission_path": "Manual -> Deep",
                    "thesis_collision": False,
                    "summary": "Manual analysis completed.",
                    "analysis_md": "### Manual Analysis\n- Done.",
                    "facts": [],
                }
            )

        monkeypatch.setattr(rt.providers, "_call_chat", counting_chat)

        ev = RawEvent(
            event_id="evt_manual_1",
            source_id="rss_yahoo",
            event_type="ticker",
            symbols=["NVDA"],
            title="NVDA beats earnings and raises guidance",
            summary="Strong datacenter revenue growth.",
            idempotency_key="manual:ai:1",
        )
        rt.store.insert_raw_event(ev)
        rt.store.enqueue_job("ingest_event", {"event_id": ev.event_id, "symbol": "NVDA"}, idempotency_key="ing:m1")
        rt.store.enqueue_job(
            "price_trigger",
            {"symbol": "NVDA", "rule_type": "price_above", "price": 150.0, "reason": "Crossed $150"},
            idempotency_key="pt:m1",
        )
        asyncio.run(rt.sentinel.drain_queue(limit=10))
        # Zero automatic LLM calls during background ingestion or price triggers
        assert llm_calls == 0
        sigs = client.get("/api/signals?symbol=NVDA").json()
        assert len(sigs) == 2

        # Manual analysis DOES call the LLM (L2 gate + L3 deep analyze)
        r = client.post(f"/api/signals/{ev.event_id}/analyze", json={"symbol": "NVDA"})
        assert r.status_code == 200
        assert llm_calls >= 1
        body = r.json()
        assert body["signal"] is not None, f"body={body} queue={[q.model_dump() for q in rt.store.list_queue_items()]}"
        assert body["signal"]["summary"] == "Manual analysis completed."


def test_prune_old_low_impact_news_preserves_high_impact_and_facts(tmp_path: Path) -> None:
    from datetime import datetime, timedelta, timezone

    store = SQLiteStore(tmp_path / "prune.db")
    try:
        old_ts = (datetime.now(timezone.utc) - timedelta(days=45)).isoformat()
        recent_ts = (datetime.now(timezone.utc) - timedelta(days=5)).isoformat()

        def _seed_pair(
            eid: str,
            sid: str,
            *,
            created_at: str,
            impact: int,
            collision: bool = False,
            title: str,
        ) -> None:
            store.insert_raw_event(
                RawEvent(
                    event_id=eid,
                    source_id="rss_test",
                    event_type="ticker",
                    symbols=["NVDA"],
                    title=title,
                    summary=f"Summary for {title}",
                    idempotency_key=f"prune:{eid}",
                    created_at=created_at,
                )
            )
            store.upsert_signal(
                Signal(
                    signal_id=sid,
                    event_id=eid,
                    symbol="NVDA",
                    strategy_id="fundamental_core",
                    impact_score=impact,
                    thesis_collision=collision,
                    summary=title,
                    analysis_md=title,
                    created_at=created_at,
                )
            )

        # 1. Old low-impact (must be pruned along with raw_event & FTS)
        _seed_pair("e_old_low", "s_old_low", created_at=old_ts, impact=4, title="UniqueOldLowToken")
        # 2. Old high-impact (must be preserved)
        _seed_pair("e_old_high", "s_old_high", created_at=old_ts, impact=8, title="UniqueOldHighToken")
        # 3. Old thesis collision (must be preserved even with low impact)
        _seed_pair(
            "e_old_col",
            "s_old_col",
            created_at=old_ts,
            impact=4,
            collision=True,
            title="UniqueOldCollisionToken",
        )
        # 4. Recent low-impact (must be preserved)
        _seed_pair("e_recent_low", "s_recent_low", created_at=recent_ts, impact=3, title="UniqueRecentLowToken")
        # 5. Old low-impact whose event_id is referenced by analysis_facts (signal pruned, fact & raw_event kept)
        _seed_pair("e_old_fact", "s_old_fact", created_at=old_ts, impact=3, title="UniqueOldFactToken")
        store.add_analysis_fact(
            AnalysisFact(
                fact_id="f_keep_1",
                symbol="NVDA",
                signal_id="s_old_fact",
                event_id="e_old_fact",
                label="Revenue",
                value_text="$35B",
                observed_at=old_ts,
                created_at=old_ts,
            )
        )

        # Sanity check FTS contains old low-impact before prune
        assert any(r["doc_id"] == "signal:s_old_low" for r in store.search_fts("UniqueOldLowToken"))

        res = store.prune_old_low_impact_news(max_age_days=30, max_impact=5)
        assert res["deleted_signals"] == 2  # s_old_low and s_old_fact
        assert res["deleted_events"] == 1  # only e_old_low (e_old_fact is referenced by analysis_facts)

        remaining_sigs = {s.signal_id for s in store.list_signals(symbol="NVDA", limit=20)}
        assert remaining_sigs == {"s_old_high", "s_old_col", "s_recent_low"}

        # FTS entry for pruned signal is removed
        assert store.search_fts("UniqueOldLowToken") == []
        assert any(r["doc_id"] == "signal:s_old_high" for r in store.search_fts("UniqueOldHighToken"))

        # Orphan raw_event deleted; referenced & preserved raw_events remain
        assert store.get_raw_event("e_old_low") is None
        assert store.get_raw_event("e_old_high") is not None
        assert store.get_raw_event("e_old_col") is not None
        assert store.get_raw_event("e_recent_low") is not None
        assert store.get_raw_event("e_old_fact") is not None

        # Long-term memory fact preserved
        facts = store.list_analysis_facts("NVDA", limit=10)
        assert any(f.fact_id == "f_keep_1" for f in facts)
    finally:
        store.close()


def test_manual_analysis_async_enqueue_and_sse_status_broadcast(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json

    settings = load_settings(db_path=tmp_path / "manual_sse.db", worker_enabled=False)
    app = create_app(settings)
    with TestClient(app) as client:
        rt = app.state.runtime
        rt.providers.update_config(
            {
                "reasoning_model": {
                    "provider_type": "openai_compat",
                    "base_url": "http://127.0.0.1:11434/v1",
                    "api_key": "",
                    "model": "reason-test",
                }
            }
        )
        ev = RawEvent(
            event_id="evt_async_1",
            source_id="rss_yahoo",
            event_type="ticker",
            symbols=["NVDA"],
            title="NVDA expands Rubin production",
            summary="Supply chain check shows strong demand.",
            idempotency_key="async:ai:1",
        )
        rt.store.insert_raw_event(ev)

        async def _collect_events(q: asyncio.Queue[dict[str, Any]]) -> list[dict[str, Any]]:
            items: list[dict[str, Any]] = []
            while not q.empty():
                items.append(q.get_nowait())
            return items

        sub_q = rt.sentinel.subscribe_quotes()
        try:
            # 1. Success path: POST returns immediately without draining, then worker broadcasts signal + done
            r = client.post(
                f"/api/signals/{ev.event_id}/analyze",
                json={"symbol": "NVDA", "drain_now": False},
            )
            assert r.status_code == 200
            body = r.json()
            assert body["drained_jobs"] == 0
            assert body["signal"] is None

            async def ok_chat(tier: Any, system_prompt: str, user_prompt: str, temperature: float = 0.2) -> str:
                return json.dumps(
                    {
                        "impact_score": 8,
                        "direction": "bullish",
                        "horizon": "quarter",
                        "transmission_path": "Async -> Done",
                        "thesis_collision": False,
                        "summary": "Async analysis succeeded.",
                        "analysis_md": "### Async\n- Done.",
                        "facts": [],
                    }
                )

            monkeypatch.setattr(rt.providers, "_call_chat", ok_chat)
            asyncio.run(rt.sentinel.drain_queue(limit=5))

            evs = asyncio.run(_collect_events(sub_q))
            types = [e.get("event") for e in evs]
            assert "signal" in types
            status_evs = [e["data"] for e in evs if e.get("event") == "analysis_status"]
            assert any(s["status"] == "done" and s["event_id"] == ev.event_id for s in status_evs)

            # 2. Failure path: worker broadcasts analysis_status=failed with error detail
            r2 = client.post(
                f"/api/signals/{ev.event_id}/analyze",
                json={"symbol": "NVDA", "drain_now": False},
            )
            assert r2.status_code == 200

            async def boom_chat(tier: Any, system_prompt: str, user_prompt: str, temperature: float = 0.2) -> str:
                raise RuntimeError("HTTP 400 (reason-test): simulated upstream error")

            monkeypatch.setattr(rt.providers, "_call_chat", boom_chat)
            asyncio.run(rt.sentinel.drain_queue(limit=5))

            evs2 = asyncio.run(_collect_events(sub_q))
            status_evs2 = [e["data"] for e in evs2 if e.get("event") == "analysis_status"]
            assert any(
                s["status"] == "failed"
                and s["event_id"] == ev.event_id
                and "simulated upstream error" in s["error"]
                for s in status_evs2
            )
        finally:
            rt.sentinel.unsubscribe_quotes(sub_q)


def test_auto_l2_score_uses_fast_model_dispatches_alerts_without_l3(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = load_settings(db_path=tmp_path / "l2_auto.db", worker_enabled=False)
    app = create_app(settings)
    with TestClient(app) as client:
        rt = app.state.runtime
        rt.providers.update_config(
            {
                "fast_model": {
                    "base_url": "https://api.example.com/v1",
                    "api_key": "sk-test-fast",
                    "model": "fast-test",
                },
                "reasoning_model": {
                    "base_url": "https://api.example.com/v1",
                    "api_key": "sk-test-reason",
                    "model": "reason-test",
                },
                "auto_l2_score": True,
                "auto_analyze": False,
            }
        )
        ev, _ = rt.store.insert_raw_event(
            RawEvent(
                event_id="evt_l2_high",
                source_id="finnhub",
                event_type="ticker",
                symbols=["NVDA"],
                title="NVDA announces major supply expansion",
                summary="Capacity doubles for next fiscal year.",
                url="https://example.com/nvda-news",
                idempotency_key="l2:auto:high",
            )
        )
        gate_calls: list[str] = []
        dispatched: list[tuple[Any, str]] = []

        async def fake_gate(**kwargs: Any) -> dict[str, Any]:
            gate_calls.append(str(kwargs.get("symbol")))
            return {
                "impact_score": 8,
                "direction": "bullish",
                "horizon": "quarter",
                "thesis_collision": False,
                "summary": "Fast model scored high impact.",
            }

        async def fake_dispatch(alert: Any, event_kind: str = "signal") -> list[dict[str, Any]]:
            dispatched.append((alert, event_kind))
            return [{"notifier_id": "macos_native", "ok": True, "detail": "ok"}]

        monkeypatch.setattr(rt.providers, "gate_event", fake_gate)
        monkeypatch.setattr(rt.notifiers, "dispatch", fake_dispatch)

        rt.store.enqueue_job(
            "ingest_event",
            {"event_id": ev.event_id, "symbol": "NVDA"},
            idempotency_key="ing:l2:high",
        )
        asyncio.run(rt.sentinel.drain_queue(limit=5))

        assert gate_calls == ["NVDA"]
        sigs = rt.store.list_signals(symbol="NVDA")
        assert len(sigs) == 1
        assert sigs[0].impact_score == 8
        assert sigs[0].direction == "bullish"
        assert sigs[0].pushed is True
        assert len(dispatched) == 1
        assert "Bullish" in dispatched[0][0].title
        assert dispatched[0][0].url == "https://example.com/nvda-news"
        assert dispatched[0][1] == "signal"
        # L3 deep_analyze must NOT be enqueued when auto_analyze is False
        deep_jobs = [j for j in rt.store.list_queue_items() if j.job_type == "deep_analyze"]
        assert deep_jobs == []


def test_bark_multi_key_time_sensitive_url_and_archive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import urllib.parse

    from app.harness.models import AlertPayload
    from app.plugins.notifiers import NotifierRegistry
    from app.storage.sqlite_store import SQLiteStore

    store = SQLiteStore(tmp_path / "bark_multi.db")
    try:
        reg = NotifierRegistry(store)
        reg.update_config(
            "bark",
            {
                "enabled": True,
                "config": {
                    "server_url": "https://api.day.app",
                    "device_key": "key_one, key_two\nkey_three",
                },
            },
        )
        seen_urls: list[str] = []

        class FakeResp:
            def raise_for_status(self) -> None:
                return None

        class FakeClient:
            def __init__(self, *args: Any, **kwargs: Any) -> None:
                pass

            async def __aenter__(self) -> FakeClient:
                return self

            async def __aexit__(self, *args: Any) -> None:
                return None

            async def get(self, url: str) -> FakeResp:
                seen_urls.append(url)
                return FakeResp()

        monkeypatch.setattr("app.plugins.notifiers.httpx.AsyncClient", FakeClient)

        alert = AlertPayload(
            alert_id="alt_bark_1",
            severity="warning",
            title="[NVDA] 8/10 · Price break",
            body="Crossed target level",
            symbol="NVDA",
            impact_score=8,
            url="https://example.com/article?id=42",
            thesis_collision=False,
        )
        res = asyncio.run(reg.dispatch(alert, event_kind="price_trigger"))
        assert {"notifier_id": "bark", "ok": True, "detail": "Bark sent (3/3)"} in res
        assert len(seen_urls) == 3
        for idx, expected_key in enumerate(("key_one", "key_two", "key_three")):
            parsed = urllib.parse.urlparse(seen_urls[idx])
            assert parsed.path.startswith(f"/{expected_key}/")
            qs = urllib.parse.parse_qs(parsed.query)
            assert qs["group"] == ["WombatWatcher"]
            assert qs["isArchive"] == ["1"]
            assert qs["level"] == ["timeSensitive"]
            assert "url" not in qs
            assert urllib.parse.quote("https://example.com/article?id=42", safe="") in parsed.path
    finally:
        store.close()


def test_notifiers_multi_target_webhooks_and_telegram_chat_ids(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.harness.models import AlertPayload
    from app.plugins.notifiers import NotifierRegistry
    from app.storage.sqlite_store import SQLiteStore

    store = SQLiteStore(tmp_path / "multi_targets.db")
    try:
        reg = NotifierRegistry(store)

        # Reject multi-URL string if any entry is private or non-HTTP
        with pytest.raises(ValueError):
            reg.update_config(
                "feishu",
                {"config": {"webhook_url": "https://open.feishu.cn/hook/a, http://127.0.0.1:8080/hook/b"}},
            )
        with pytest.raises(ValueError):
            reg.update_config(
                "feishu",
                {"config": {"webhook_url": "https://open.feishu.cn/hook/a, ftp://example.com/hook"}},
            )

        reg.update_config("macos_native", {"enabled": False})
        reg.update_config(
            "feishu",
            {
                "enabled": True,
                "config": {
                    "webhook_url": "https://open.feishu.cn/hook/1\nhttps://open.feishu.cn/hook/2",
                },
            },
        )
        reg.update_config(
            "telegram",
            {
                "enabled": True,
                "config": {
                    "bot_token": "123:abc",
                    "chat_id": "-100111, -100222",
                },
            },
        )

        posts: list[tuple[str, dict[str, Any]]] = []

        class FakeResp:
            def raise_for_status(self) -> None:
                return None

        class FakeClient:
            def __init__(self, *args: Any, **kwargs: Any) -> None:
                pass

            async def __aenter__(self) -> FakeClient:
                return self

            async def __aexit__(self, *args: Any) -> None:
                return None

            async def post(self, url: str, json: dict[str, Any]) -> FakeResp:
                posts.append((url, json))
                return FakeResp()

        monkeypatch.setattr("app.plugins.notifiers.httpx.AsyncClient", FakeClient)

        alert = AlertPayload(
            alert_id="alt_multi_1",
            severity="warning",
            title="[NVDA] 8/10 · Test",
            body="Multi-group dispatch test",
            symbol="NVDA",
            impact_score=8,
        )
        res = asyncio.run(reg.dispatch(alert, event_kind="signal"))
        assert {"notifier_id": "feishu", "ok": True, "detail": "Feishu sent (2/2)"} in res
        assert {"notifier_id": "telegram", "ok": True, "detail": "Telegram sent (2/2)"} in res

        feishu_urls = [u for u, _ in posts if "feishu.cn" in u]
        assert feishu_urls == [
            "https://open.feishu.cn/hook/1",
            "https://open.feishu.cn/hook/2",
        ]
        tg_chats = [body["chat_id"] for u, body in posts if "api.telegram.org" in u]
        assert tg_chats == ["-100111", "-100222"]
    finally:
        store.close()

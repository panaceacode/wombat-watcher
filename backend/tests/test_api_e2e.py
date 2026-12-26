from __future__ import annotations

from pathlib import Path
from typing import Callable

from fastapi.testclient import TestClient

from app.config import load_settings
from app.harness.models import RawEvent
from app.main import create_app
from app.runtime import AppRuntime


def test_api_end_to_end(
    tmp_path: Path, enable_stub_llm: Callable[[AppRuntime], None]
) -> None:
    settings = load_settings(db_path=tmp_path / "e2e.db", worker_enabled=False)
    app = create_app(settings)
    with TestClient(app) as client:
        # 1. Clean initial live defaults (no mock mode, no fake prices/demo signals)
        hz = client.get("/healthz")
        assert hz.status_code == 200
        hz_data = hz.json()
        assert hz_data["status"] == "ok"
        assert hz_data["journal_mode"] == "wal"
        assert hz_data["trading_enabled"] is False
        assert hz_data["tickers_count"] == 6
        assert hz_data["provider_mode"] == "unconfigured"

        wl = client.get("/api/watchlist").json()
        assert {t["symbol"] for t in wl} == {"NVDA", "GOOGL", "MSFT", "INTC", "SOFI", "BULL"}
        assert all(t["status"] == "watching" and t["last_price"] is None for t in wl)
        assert client.get("/api/signals").json() == []

        # Simulation endpoint must be gone (404)
        assert client.post("/api/watchlist/NVDA/simulate-price", json={"price": 100.0}).status_code == 404

        # Unconfigured LLM endpoints return clean 400 with actionable message
        assert client.post("/api/chat/NVDA", json={"message": "hello"}).status_code == 400
        assert client.post("/api/macro/cpi/trigger", json={"actual_value": "2.4"}).status_code == 400

        rt = app.state.runtime
        rt.store.insert_raw_event(
            RawEvent(
                event_id="evt_unconf_1",
                source_id="rss_yahoo",
                event_type="ticker",
                symbols=["NVDA"],
                title="NVDA live earnings release",
                idempotency_key="e2e:nvda:1",
            )
        )
        assert (
            client.post("/api/signals/evt_unconf_1/analyze", json={"symbol": "NVDA"}).status_code == 400
        )

        # 2. User/Finnhub populates metrics -> custom Decimal valuation works deterministically
        patch_sofi = client.patch(
            "/api/watchlist/SOFI",
            json={"metrics": {"bvps": 5.95, "roe": 0.08}, "last_price": 15.0},
        )
        assert patch_sofi.status_code == 200

        prev = client.post(
            "/api/plugins/valuation/preview",
            json={
                "symbol": "SOFI",
                "valuation": {
                    "method": "pb_roe",
                    "label": "P/B-ROE",
                    "formula": "bvps * (roe / required_return)",
                    "params": {"required_return": 0.08},
                },
            },
        )
        assert prev.status_code == 200
        assert prev.json()["fair_value"] == 5.95

        # 3. Configure LLM router -> live mode enabled across macro, chat, re-analysis
        enable_stub_llm(rt)
        assert client.get("/healthz").json()["provider_mode"] == "live:test-reason"

        # Macro subscription toggle & trigger
        macros = client.get("/api/macro").json()
        assert len(macros) == 15
        trig = client.post("/api/macro/cpi/trigger", json={"actual_value": "2.4", "drain_now": True})
        assert trig.status_code == 200
        # 1 macro_release job + 3 per-symbol deep_analyze jobs promoted and drained
        assert trig.json()["drained_jobs"] == 4

        # Interactive AI chat + commit note
        chat_res = client.post("/api/chat/NVDA", json={"message": "如果云厂 CapEx 放缓 10% 怎么看？"})
        assert chat_res.status_code == 200
        assert "Test Stub Reply" in chat_res.json()["assistant"]["content"]

        note_res = client.post(
            "/api/chat/NVDA/commit-note",
            json={"title": "CapEx 压力测试", "content": "10% 放缓未触及 15% 红线。"},
        )
        assert note_res.status_code == 200

        # Manual action journal + behavior mirror
        act = client.post(
            "/api/journal/actions",
            json={
                "symbol": "SOFI",
                "action_type": "buy",
                "price": 15.0,
                "shares": 50,
                "rationale": "小仓位跟踪数字银行飞轮",
                "checklist": [{"item": "写明证伪红线?", "checked": True}],
                "sync_holding": True,
            },
        )
        assert act.status_code == 200
        bm = client.post("/api/journal/behavior-mirror")
        assert bm.status_code == 200
        assert len(bm.json()) >= 2

        # Strategy switching manual re-analysis on an existing event
        sigs = client.get("/api/signals").json()
        assert len(sigs) >= 3
        ev_id = sigs[0]["event_id"]
        re_run = client.post(
            f"/api/signals/{ev_id}/analyze",
            json={"symbol": sigs[0]["symbol"], "strategy_id": "macro-catalyst"},
        )
        assert re_run.status_code == 200
        assert re_run.json()["signal"]["strategy_id"] == "macro-catalyst"

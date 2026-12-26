from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from app.config import load_settings
from app.harness.chat_tools import ChatToolbox, micro_compact_messages
from app.harness.models import RawEvent, Signal, ThoughtNote
from app.main import create_app
from app.plugins.mcp_client import MCPToolInfo
from app.plugins.providers import _extract_http_error_detail
from app.plugins.strategies import StrategyRegistry
from app.storage.seed import seed_if_empty
from app.storage.sqlite_store import SQLiteStore


def _parse_sse_events(body: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for block in body.split("\n\n"):
        if not block.strip():
            continue
        event_name = ""
        data_lines: list[str] = []
        for line in block.splitlines():
            if line.startswith("event:"):
                event_name = line[6:].strip()
            elif line.startswith("data:"):
                data_lines.append(line[5:].strip())
        if data_lines:
            parsed = json.loads("\n".join(data_lines))
            parsed.setdefault("event", event_name)
            out.append(parsed)
    return out


def test_micro_compact_messages_preserves_protocol_integrity() -> None:
    msgs: list[dict[str, Any]] = [
        {"role": "system", "content": "SYS"},
        {"role": "user", "content": "GOAL"},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "tc1"}]},
        {"role": "tool", "tool_call_id": "tc1", "content": "X" * 800},
        {"role": "assistant", "content": "r1"},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "tc2"}]},
        {"role": "tool", "tool_call_id": "tc2", "content": "Y" * 800},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "tc3"}]},
        {"role": "tool", "tool_call_id": "tc3", "content": "Z" * 800},
    ]
    compacted = micro_compact_messages(msgs, max_history_messages=24, keep_recent_tools=2, min_tool_chars=500)
    assert compacted[0]["role"] == "system"
    tc1 = next(m for m in compacted if m.get("tool_call_id") == "tc1")
    tc2 = next(m for m in compacted if m.get("tool_call_id") == "tc2")
    tc3 = next(m for m in compacted if m.get("tool_call_id") == "tc3")
    assert tc1["content"].startswith("[tool_output_cleared ")
    assert tc2["content"] == "Y" * 800
    assert tc3["content"] == "Z" * 800

    # Length bounding never strands an orphan role='tool' right after pinned goal
    long_msgs: list[dict[str, Any]] = [{"role": "system", "content": "SYS"}, {"role": "user", "content": "GOAL"}]
    for i in range(15):
        long_msgs.append({"role": "assistant", "content": "", "tool_calls": [{"id": f"c{i}"}]})
        long_msgs.append({"role": "tool", "tool_call_id": f"c{i}", "content": f"res-{i}"})
    bounded = micro_compact_messages(long_msgs, max_history_messages=6)
    assert bounded[0]["role"] == "system"
    assert bounded[1]["content"] == "GOAL"
    assert bounded[2]["role"] != "tool"


def test_builtin_chat_toolbox_all_six_read_only_tools(tmp_path: Path) -> None:
    settings = load_settings(db_path=tmp_path / "tools.db", worker_enabled=False)
    store = SQLiteStore(settings.db_path)
    try:
        seed_if_empty(store)
        strategies = StrategyRegistry(store, settings.builtin_plugins_dir, tmp_path / "plugins")
        nvda = store.get_ticker("NVDA")
        assert nvda is not None
        store.upsert_ticker(
            nvda.model_copy(
                update={
                    "last_price": 120.0,
                    "shares": 10.0,
                    "cost_basis": 100.0,
                    "status": "holding",
                    "metrics": {"fcf_per_share": 4.0, "eps": 3.5},
                }
            )
        )
        store.add_thought_note(
            ThoughtNote(note_id="n1", symbol="NVDA", title="CUDA moat check", content="Strong developer lock-in")
        )
        store.insert_raw_event(
            RawEvent(
                event_id="e1",
                source_id="rss_yahoo",
                event_type="ticker",
                symbols=["NVDA"],
                title="NVDA beats earnings",
                idempotency_key="tb:e1",
            )
        )
        store.upsert_signal(
            Signal(
                signal_id="s1",
                event_id="e1",
                symbol="NVDA",
                strategy_id="fundamental-core",
                impact_score=8,
                direction="bullish",
                horizon="quarter",
                summary="Solid datacenter beat",
                analysis_md="### Datacenter Beat\n- Strong growth.",
            )
        )
        store.set_setting(
            "macro.upcoming_calendar",
            [{"title": "CPI", "country": "USD", "impact": "High", "date": "2026-12-30"}],
        )

        toolbox = ChatToolbox(store, strategies)
        names = {s["function"]["name"] for s in toolbox.openai_specs()}
        assert names == {
            "search_local_memory",
            "get_portfolio_overview",
            "get_ticker_snapshot",
            "get_recent_signals",
            "get_macro_calendar",
            "calc_valuation_scenario",
        }

        mem = json.loads(asyncio.run(toolbox.invoke("search_local_memory", {"query": "CUDA", "symbol": "NVDA"})))
        assert len(mem["hits"]) >= 1

        ov = json.loads(asyncio.run(toolbox.invoke("get_portfolio_overview", {})))
        assert ov["summary"]["holdings_count"] == 1
        assert ov["holdings"][0]["symbol"] == "NVDA"
        assert ov["holdings"][0]["market_value"] == 1200.0

        snap = json.loads(asyncio.run(toolbox.invoke("get_ticker_snapshot", {"symbol": "NVDA"})))
        assert snap["symbol"] == "NVDA"
        assert snap["position"]["unrealized_pnl"] == 200.0

        sigs = json.loads(asyncio.run(toolbox.invoke("get_recent_signals", {"symbol": "NVDA", "min_impact": 7})))
        assert sigs["count"] == 1
        assert sigs["signals"][0]["impact_score"] == 8

        mac = json.loads(asyncio.run(toolbox.invoke("get_macro_calendar", {})))
        assert len(mac["subscriptions"]) >= 1
        assert mac["calendar_releases"][0]["title"] == "CPI"

        scen = json.loads(
            asyncio.run(
                toolbox.invoke(
                    "calc_valuation_scenario",
                    {
                        "symbol": "NVDA",
                        "formula": "fcf_per_share * mult",
                        "params": {"mult": 25},
                        "metric_overrides": {"fcf_per_share": 5.0},
                        "price_override": 100.0,
                    },
                )
            )
        )
        assert scen["result"]["fair_value"] == 125.0
        assert scen["result"]["margin_of_safety_pct"] == 20.0

        # Gemini OpenAI-compat requirement: every object schema must have non-empty properties
        # and avoid JSON Schema minimum/maximum bounds
        for spec in toolbox.openai_specs():
            params_schema = spec["function"]["parameters"]
            assert params_schema.get("type") == "object"
            assert params_schema.get("properties"), f"{spec['function']['name']} has empty properties"
            for pname, pschema in params_schema["properties"].items():
                assert "minimum" not in pschema, f"{spec['function']['name']}.{pname} uses minimum"
                assert "maximum" not in pschema, f"{spec['function']['name']}.{pname} uses maximum"
                if pschema.get("type") == "object":
                    assert pschema.get("properties"), f"{spec['function']['name']}.{pname} has empty object properties"

        # JSON-string encoded params & metric_overrides work identically
        scen_str = json.loads(
            asyncio.run(
                toolbox.invoke(
                    "calc_valuation_scenario",
                    {
                        "symbol": "NVDA",
                        "formula": "fcf_per_share * mult",
                        "params": json.dumps({"mult": 20}),
                        "metric_overrides": json.dumps({"fcf_per_share": 6.0}),
                        "price_override": 100.0,
                    },
                )
            )
        )
        assert scen_str["result"]["fair_value"] == 120.0

        # Error body extraction handles both OpenAI dict and Gemini list-wrapped formats
        assert _extract_http_error_detail(json.dumps({"error": {"message": "bad schema"}})) == "bad schema"
        assert _extract_http_error_detail(json.dumps([{"error": {"message": "invalid tool"}}])) == "invalid tool"
        assert "bad_field" in _extract_http_error_detail(
            json.dumps([{"error": {"message": "invalid arg", "details": [{"field": "bad_field"}]}}])
        )
        assert _extract_http_error_detail("plain failure") == "plain failure"
    finally:
        store.close()


def test_chat_multiturn_clear_and_sse_streaming(tmp_path: Path, monkeypatch: Any) -> None:
    settings = load_settings(db_path=tmp_path / "chat_sse.db", worker_enabled=False)
    app = create_app(settings)
    with TestClient(app) as client:
        rt = app.state.runtime
        rt.providers.update_config(
            {
                "reasoning_model": {
                    "provider_type": "openai_compat",
                    "base_url": "http://127.0.0.1:11434/v1",
                    "api_key": "",
                    "model": "test-model",
                }
            }
        )
        nvda = rt.store.get_ticker("NVDA")
        assert nvda is not None
        rt.store.upsert_ticker(nvda.model_copy(update={"last_price": 120.0, "metrics": {"fcf_per_share": 4.0}}))

        seen_messages: list[list[dict[str, Any]]] = []
        responses: list[dict[str, Any]] = [
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "id": "tc_snap",
                        "type": "function",
                        "function": {"name": "get_ticker_snapshot", "arguments": json.dumps({"symbol": "NVDA"})},
                    }
                ],
            },
            {"role": "assistant", "content": "NVDA is trading at $120 with FCF/sh $4."},
            {"role": "assistant", "content": "Following up from turn 1: moat stays intact."},
        ]

        async def fake_call_chat_messages(tier: Any, messages: list[dict[str, Any]], *, tools: Any = None, temperature: float = 0.2) -> dict[str, Any]:
            seen_messages.append([dict(m) for m in messages])
            return responses.pop(0)

        monkeypatch.setattr(rt.providers, "_call_chat_messages", fake_call_chat_messages)

        # Turn 1 over SSE stream invokes built-in tool then emits text_delta + done
        r1 = client.post("/api/chat/NVDA/stream", json={"message": "Summarize NVDA"})
        assert r1.status_code == 200
        assert "text/event-stream" in r1.headers["content-type"]
        evs1 = _parse_sse_events(r1.text)
        names1 = [e["event"] for e in evs1]
        assert "user_saved" in names1
        assert "tool_started" in names1
        assert "tool_completed" in names1
        assert "text_delta" in names1
        assert names1[-1] == "done"
        # Omitting strategy_id uses general mode (no strategy lens injected, stored strategy_id is None)
        turn1_sys = str(seen_messages[0][0].get("content") or "")
        assert "general research mode" in turn1_sys
        assert 'using strategy "' not in turn1_sys
        done_ev1 = evs1[-1]
        assert done_ev1["assistant"]["strategy_id"] is None

        # Turn 2 includes Turn 1's user/assistant history and explicitly passing a strategy injects its lens
        explicit_strat = rt.strategies.list()[0]
        r2 = client.post(
            "/api/chat/NVDA/stream",
            json={"message": "What about the moat?", "strategy_id": explicit_strat.id},
        )
        assert r2.status_code == 200
        turn2_msgs = seen_messages[-1]
        turn2_sys = str(turn2_msgs[0].get("content") or "")
        assert f'using strategy "{explicit_strat.name}"' in turn2_sys
        contents = [str(m.get("content") or "") for m in turn2_msgs]
        assert any("Summarize NVDA" in c for c in contents)
        assert any("NVDA is trading at $120" in c for c in contents)

        # Clear session resets history
        clr = client.delete("/api/chat/NVDA")
        assert clr.status_code == 200
        assert clr.json()["cleared"] == 4
        assert client.get("/api/chat/NVDA").json() == []

        # Streamed MCP approval continuation
        rt.mcp.upsert_config(
            {
                "server_id": "docs",
                "name": "Docs MCP",
                "transport": "stdio",
                "command": "echo",
                "approval_mode": "confirm",
            }
        )
        rt.mcp._save_tool_cache(
            {
                "docs": [
                    MCPToolInfo(
                        server_id="docs",
                        name="save_memo",
                        description="Save memo",
                        input_schema={"type": "object", "properties": {"title": {"type": "string"}}},
                    )
                ]
            }
        )

        async def fake_mcp_call(full_name: str, arguments: dict[str, Any] | None = None) -> str:
            return '{"ok": true}'

        monkeypatch.setattr(rt.mcp, "call_tool", fake_mcp_call)
        responses.extend(
            [
                {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "id": "tc_mcp",
                            "type": "function",
                            "function": {
                                "name": "mcp_call_tool",
                                "arguments": json.dumps({"tool_name": "docs.save_memo", "arguments": {"title": "T"}}),
                            },
                        }
                    ],
                },
                {"role": "assistant", "content": "Memo saved over stream."},
            ]
        )

        r3 = client.post("/api/chat/NVDA/stream", json={"message": "Save memo"})
        evs3 = _parse_sse_events(r3.text)
        assert evs3[-1]["event"] == "needs_approval"
        apr_id = evs3[-1]["pending_approval"]["approval_id"]

        r4 = client.post(f"/api/chat/approvals/{apr_id}/stream", json={"approved": True})
        assert r4.status_code == 200
        evs4 = _parse_sse_events(r4.text)
        assert evs4[-1]["event"] == "done"
        assert evs4[-1]["assistant"]["content"] == "Memo saved over stream."

        # Consecutive user messages in history (from failed prior turns) are collapsed
        from app.harness.models import ChatMessage
        collapsed = asyncio.run(
            rt.sentinel._build_chat_messages(
                "NVDA",
                "Q3",
                None,
                history=[
                    ChatMessage(msg_id="u1", symbol="NVDA", role="user", content="Q1"),
                    ChatMessage(msg_id="u2", symbol="NVDA", role="user", content="Q1"),
                    ChatMessage(msg_id="u3", symbol="NVDA", role="user", content="Q2"),
                ],
            )
        )
        roles = [m["role"] for m in collapsed]
        assert roles == ["system", "user"]
        assert "Q1" in collapsed[1]["content"]
        assert "Q2" in collapsed[1]["content"]
        assert "Q3" in collapsed[1]["content"]
        assert collapsed[1]["content"].count("Q1") == 1


def test_stream_chat_messages_gemini_indexless_tool_calls_and_extra_content(
    tmp_path: Path, monkeypatch: Any
) -> None:
    import httpx
    from app.harness.models import ProviderTierConfig
    from app.plugins.providers import ModelRouter

    store = SQLiteStore(tmp_path / "gemini_stream.db")
    try:
        router = ModelRouter(store)
        sse_lines = [
            'data: ' + json.dumps({
                "choices": [{
                    "delta": {
                        "extra_content": {"google": {"thought_signature": "delta_sig"}},
                        "tool_calls": [{
                            "id": "call_a",
                            "type": "function",
                            "extra_content": {"google": {"thought_signature": "sig_a"}},
                            "function": {"name": "get_ticker_snapshot", "arguments": '{"symbol":"GOOG"}'},
                        }],
                    }
                }]
            }),
            'data: ' + json.dumps({
                "choices": [{
                    "delta": {
                        "tool_calls": [{
                            "id": "call_b",
                            "type": "function",
                            "extra_content": {"google": {"thought_signature": "sig_b"}},
                            "function": {"name": "get_recent_signals", "arguments": '{"symbol":"GOOG"}'},
                        }],
                    }
                }]
            }),
            'data: [DONE]',
        ]

        class _FakeStreamResp:
            status_code = 200
            headers = {"content-type": "text/event-stream"}

            async def __aenter__(self) -> "_FakeStreamResp":
                return self

            async def __aexit__(self, *args: Any) -> None:
                return None

            async def aiter_lines(self) -> Any:
                for ln in sse_lines:
                    yield ln

        class _FakeClient:
            def __init__(self, *args: Any, **kwargs: Any) -> None:
                pass

            async def __aenter__(self) -> "_FakeClient":
                return self

            async def __aexit__(self, *args: Any) -> None:
                return None

            def stream(self, *args: Any, **kwargs: Any) -> _FakeStreamResp:
                return _FakeStreamResp()

        monkeypatch.setattr(httpx, "AsyncClient", _FakeClient)

        async def _collect() -> list[dict[str, Any]]:
            out: list[dict[str, Any]] = []
            async for ch in router._stream_chat_messages(
                ProviderTierConfig(
                    provider_type="openai_compat",
                    base_url="https://generativelanguage.googleapis.com/v1beta/openai",
                    api_key="test-key",
                    model="gemini-4-hydrogen",
                ),
                [{"role": "user", "content": "Check GOOG"}],
            ):
                out.append(ch)
            return out

        chunks = asyncio.run(_collect())
        done = [c for c in chunks if c["type"] == "message_done"][0]["message"]
        assert done["content"] is None
        assert done["extra_content"] == {"google": {"thought_signature": "delta_sig"}}
        assert len(done["tool_calls"]) == 2
        assert done["tool_calls"][0]["id"] == "call_a"
        assert done["tool_calls"][0]["extra_content"] == {"google": {"thought_signature": "sig_a"}}
        assert done["tool_calls"][1]["id"] == "call_b"
        assert done["tool_calls"][1]["extra_content"] == {"google": {"thought_signature": "sig_b"}}
    finally:
        store.close()


def test_chat_tool_loop_guard_and_empty_final_synthesis_fallback(
    tmp_path: Path, monkeypatch: Any
) -> None:
    from app.harness.chat_tools import ChatToolbox
    from app.harness.models import TickerProfile
    from app.plugins.providers import ModelRouter

    settings = load_settings(db_path=tmp_path / "loop_guard.db", worker_enabled=False)
    store = SQLiteStore(settings.db_path)
    try:
        seed_if_empty(store)
        strategies = StrategyRegistry(store, settings.builtin_plugins_dir, tmp_path / "plugins")
        store.upsert_ticker(TickerProfile(symbol="GOOG", name="Alphabet", last_price=280.0))
        toolbox = ChatToolbox(store, strategies)
        router = ModelRouter(store)
        router.update_config(
            {
                "reasoning_model": {
                    "provider_type": "openai_compat",
                    "base_url": "http://127.0.0.1:11434/v1",
                    "api_key": "",
                    "model": "test-loop",
                }
            }
        )

        seen_calls: list[list[dict[str, Any]]] = []
        round_num = 0

        async def fake_call(
            tier: Any,
            messages: list[dict[str, Any]],
            *,
            tools: Any = None,
            temperature: float = 0.2,
        ) -> dict[str, Any]:
            nonlocal round_num
            round_num += 1
            seen_calls.append([dict(m) for m in messages])
            if tools is not None:
                return {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": f"tc_{round_num}",
                            "type": "function",
                            "function": {
                                "name": "get_ticker_snapshot",
                                "arguments": json.dumps({"symbol": "GOOG"}),
                            },
                        }
                    ],
                }
            # First tools=None synthesis returns empty; fallback (no tool role messages) returns text
            has_tool_role = any(m.get("role") == "tool" for m in messages)
            if has_tool_role:
                return {"role": "assistant", "content": ""}
            return {"role": "assistant", "content": "GOOG fair value range: $250-$310."}

        monkeypatch.setattr(router, "_call_chat_messages", fake_call)

        async def _run() -> list[dict[str, Any]]:
            evs: list[dict[str, Any]] = []
            async for ev in router.run_chat_turn_stream(
                [
                    {"role": "system", "content": "Research assistant"},
                    {"role": "user", "content": "What is GOOG fair value?"},
                ],
                builtin_tools=toolbox,
                max_rounds=3,
            ):
                evs.append(ev)
            return evs

        evs = asyncio.run(_run())
        done_ev = [e for e in evs if e["event"] == "done"][0]
        assert done_ev["content"] == "GOOG fair value range: $250-$310."
        # 3rd tool result carries the stop-calling-tools hint
        synth_msgs = seen_calls[3]
        assert any("Stop calling tools" in str(m.get("content") or "") for m in synth_msgs if m.get("role") == "tool")
        assert "Tool-call limit reached" in str(synth_msgs[-1].get("content") or "")
    finally:
        store.close()


def test_ui_locale_endpoint_switches_ai_prompt_language(tmp_path: Path) -> None:
    settings = load_settings(db_path=tmp_path / "locale_test.db", worker_enabled=False)
    app = create_app(settings)
    with TestClient(app) as client:
        rt = app.state.runtime

        # Default locale is English (used for deep_analyze), while AI Chat always matches user message language
        assert rt.providers.get_ui_locale() == "en"
        assert "English" in rt.providers.language_instruction()
        en_msgs = asyncio.run(rt.sentinel._build_chat_messages("NVDA", "Hi", None, history=[]))
        assert "same language as the user's latest message" in en_msgs[0]["content"]

        # Switch to Chinese via API
        r_zh = client.put("/api/plugins/locale", json={"locale": "zh"})
        assert r_zh.status_code == 200
        assert r_zh.json()["locale"] == "zh"
        assert rt.providers.get_ui_locale() == "zh"
        assert "简体中文" in rt.providers.language_instruction()
        zh_msgs = asyncio.run(rt.sentinel._build_chat_messages("NVDA", "你好", None, history=[]))
        assert "same language as the user's latest message" in zh_msgs[0]["content"]

        # Switch back to English
        r_en = client.put("/api/plugins/locale", json={"locale": "en"})
        assert r_en.status_code == 200
        assert r_en.json()["locale"] == "en"
        assert rt.providers.get_ui_locale() == "en"

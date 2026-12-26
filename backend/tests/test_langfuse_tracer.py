from __future__ import annotations

import json
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from fastapi.testclient import TestClient

from app.config import load_settings
from app.main import create_app
from app.plugins.langfuse_tracer import LangfuseConfig, LangfuseTracer, sanitize_for_trace
from app.storage.sqlite_store import SQLiteStore


class _FakeObs:
    def __init__(self, record: dict[str, Any]) -> None:
        self.record = record
        self.trace_id = record.get("trace_id", "trace_fake_123")

    def update(self, **kwargs: Any) -> None:
        self.record.setdefault("updates", []).append(kwargs)

    def update_trace(self, **kwargs: Any) -> None:
        self.record["trace_meta"] = kwargs


class _FakeLangfuseClient:
    def __init__(self, config: LangfuseConfig, sink: list[dict[str, Any]], *, auth_ok: bool = True) -> None:
        self.config = config
        self.sink = sink
        self.auth_ok = auth_ok
        self.flushed = 0
        self.closed = 0

    def auth_check(self) -> bool:
        return self.auth_ok

    @contextmanager
    def start_as_current_observation(self, **kwargs: Any) -> Iterator[_FakeObs]:
        rec = dict(kwargs)
        rec["trace_id"] = "trace_fake_123"
        self.sink.append(rec)
        yield _FakeObs(rec)

    def flush(self) -> None:
        self.flushed += 1

    def shutdown(self) -> None:
        self.closed += 1


def test_sanitize_for_trace_redacts_secrets_and_truncates() -> None:
    cleaned = sanitize_for_trace(
        {
            "api_key": "sk-1234567890abcdef",
            "nested": {
                "authorization": "Bearer supersecret12345",
                "text": "Header Bearer abcdef12345 and pk-lf-123456789 and sk-lf-987654321 and sk-proj123456789",
            },
            "long": "A" * 500,
        },
        max_str_len=120,
    )
    assert cleaned["api_key"] == "[REDACTED]"
    assert cleaned["nested"]["authorization"] == "[REDACTED]"
    txt = cleaned["nested"]["text"]
    assert "abcdef12345" not in txt
    assert "pk-lf-123456789" not in txt
    assert "sk-lf-987654321" not in txt
    assert "sk-proj123456789" not in txt
    assert cleaned["long"].startswith("A" * 120 + "...[truncated ")


def test_langfuse_tracer_lifecycle_masking_and_fail_silent(tmp_path: Path) -> None:
    store = SQLiteStore(tmp_path / "lf.db")
    sink: list[dict[str, Any]] = []
    clients: list[_FakeLangfuseClient] = []

    def _factory(cfg: LangfuseConfig) -> _FakeLangfuseClient:
        cli = _FakeLangfuseClient(cfg, sink, auth_ok=True)
        clients.append(cli)
        return cli

    try:
        tracer = LangfuseTracer(store, client_factory=_factory)
        assert tracer.active is False
        assert tracer.status()["mode"] == "disabled"

        pub = tracer.update_config(
            {
                "enabled": True,
                "public_key": "pk-lf-test-1234",
                "secret_key": "sk-lf-real-secret-9999",
                "host": "http://127.0.0.1:3000",
                "environment": "dev",
            }
        )
        assert pub["status"]["active"] is True
        assert pub["secret_key"] != "sk-lf-real-secret-9999"
        assert "..." in pub["secret_key"]

        # Updating with masked secret keeps real secret
        tracer.update_config({"environment": "staging", "secret_key": pub["secret_key"]})
        assert tracer.config.secret_key == "sk-lf-real-secret-9999"
        assert tracer.config.environment == "staging"
        assert clients[0].closed == 1

        # auth_check passes via temp client
        chk = tracer.auth_check()
        assert chk["ok"] is True

        # Fail-silent when client factory raises
        def _broken_factory(_cfg: LangfuseConfig) -> Any:
            raise RuntimeError("boom")

        broken = LangfuseTracer(store, client_factory=_broken_factory)
        assert broken.active is False
        assert "boom" in broken.status()["last_error"]
        with broken.trace_run(name="test") as h:
            h.set_output({"ok": True})
        assert broken.auth_check()["ok"] is False
    finally:
        store.close()


def test_langfuse_api_and_ai_chat_trace_emission(tmp_path: Path, monkeypatch: Any) -> None:
    settings = load_settings(db_path=tmp_path / "lf_api.db", worker_enabled=False)
    app = create_app(settings)
    sink: list[dict[str, Any]] = []

    with TestClient(app) as client:
        rt = app.state.runtime
        rt.langfuse._client_factory = lambda cfg: _FakeLangfuseClient(cfg, sink, auth_ok=True)

        g0 = client.get("/api/plugins/langfuse")
        assert g0.status_code == 200
        assert g0.json()["status"]["active"] is False

        put = client.put(
            "/api/plugins/langfuse",
            json={
                "enabled": True,
                "public_key": "pk-lf-api-111",
                "secret_key": "sk-lf-api-222222",
                "host": "https://cloud.langfuse.com",
                "environment": "test",
            },
        )
        assert put.status_code == 200
        assert put.json()["status"]["active"] is True

        chk = client.post("/api/plugins/langfuse/test", json={"secret_key": put.json()["secret_key"]})
        assert chk.status_code == 200
        assert chk.json()["ok"] is True

        # Configure stub LLM returning one tool call + usage, then final answer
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
        responses = [
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "id": "tc_1",
                        "type": "function",
                        "function": {"name": "get_ticker_snapshot", "arguments": json.dumps({"symbol": "NVDA"})},
                    }
                ],
                "_usage": {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120},
            },
            {
                "role": "assistant",
                "content": "Traced reply.",
                "_usage": {"prompt_tokens": 140, "completion_tokens": 10, "total_tokens": 150},
            },
        ]

        async def fake_call_chat_messages(tier: Any, messages: list[dict[str, Any]], *, tools: Any = None, temperature: float = 0.2) -> dict[str, Any]:
            # Ensure internal _usage key never leaks into outbound messages
            assert all("_usage" not in m for m in messages)
            return responses.pop(0)

        monkeypatch.setattr(rt.providers, "_call_chat_messages", fake_call_chat_messages)

        res = client.post("/api/chat/NVDA/stream", json={"message": "Check NVDA"})
        assert res.status_code == 200

        obs_names = [o["name"] for o in sink]
        assert "wombat_watcher.ai_chat" in obs_names
        assert "wombat_watcher.ai_chat.step" in obs_names
        assert "tool.get_ticker_snapshot" in obs_names
        gens = [o for o in sink if o["as_type"] == "generation"]
        assert len(gens) == 2
        assert gens[0]["updates"][0]["usage_details"] == {"input": 100, "output": 20, "total": 120}
        assert gens[1]["updates"][0]["usage_details"] == {"input": 140, "output": 10, "total": 150}
        assert rt.langfuse.status()["traces_emitted"] == 1

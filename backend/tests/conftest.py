from __future__ import annotations

import json
from typing import Any, Callable

import pytest

from app.runtime import AppRuntime


@pytest.fixture
def enable_stub_llm(monkeypatch: pytest.MonkeyPatch) -> Callable[[AppRuntime], None]:
    """Configure a test-only LLM stub (never present in production code) for offline pytest runs."""

    def _apply(rt: AppRuntime) -> None:
        rt.providers.update_config(
            {
                "fast_model": {
                    "provider_type": "openai_compat",
                    "base_url": "https://api.example.com/v1",
                    "api_key": "test-fast-key-123456",
                    "model": "test-fast",
                },
                "reasoning_model": {
                    "provider_type": "openai_compat",
                    "base_url": "https://api.example.com/v1",
                    "api_key": "test-reason-key-123456",
                    "model": "test-reason",
                },
                "auto_analyze": True,
            }
        )

        async def _fake_chat(
            tier: Any,
            system_prompt: str,
            user_prompt: str,
            temperature: float = 0.2,
        ) -> str:
            if "analysis_md" in system_prompt:
                return json.dumps(
                    {
                        "impact_score": 8,
                        "direction": "bullish",
                        "horizon": "quarter",
                        "transmission_path": "Event -> Fundamentals -> Valuation",
                        "thesis_collision": False,
                        "summary": "Stubbed L3 analysis summary for test verification.",
                        "analysis_md": "### Stubbed Analysis\n- Verified offline in pytest.",
                        "facts": [
                            {
                                "fact_type": "metric",
                                "label": "Test Guidance Fact",
                                "value_text": "Stubbed test fact writeback",
                                "numeric_value": 1.0,
                                "direction": "bullish",
                            }
                        ],
                    },
                    ensure_ascii=False,
                )
            if "impact_score" in system_prompt:
                return json.dumps(
                    {
                        "impact_score": 8,
                        "direction": "bullish",
                        "horizon": "quarter",
                        "thesis_collision": False,
                        "summary": "Stubbed L2 gate summary.",
                    },
                    ensure_ascii=False,
                )
            return f"[Test Stub Reply] Focused analysis for prompt: {user_prompt[:80]}"

        monkeypatch.setattr(rt.providers, "_call_chat", _fake_chat)

    return _apply

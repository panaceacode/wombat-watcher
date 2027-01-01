from __future__ import annotations

import json
import logging
import os
import re
import time
from collections.abc import AsyncIterator
from contextlib import nullcontext
from typing import Any
from urllib.parse import urlparse

import httpx

from app.harness.models import (
    ProviderConfig,
    ProviderTierConfig,
    SignalDirection,
    SignalHorizon,
    StrategyPack,
    ValuationResult,
)
from app.plugins import validate_http_url
from app.storage.base import Storage

logger = logging.getLogger(__name__)

PROVIDER_SETTINGS_KEY = "plugins.providers"
_VALID_TIERS = {"fast_model", "reasoning_model", "embedding_model"}
_VALID_DIRECTIONS = {"bullish", "bearish", "neutral", "mixed"}
_VALID_HORIZONS = {"noise", "quarter", "structural"}


class ProviderNotConfiguredError(RuntimeError):
    """Raised when an AI operation is requested before configuring a real LLM endpoint."""


def _coerce_direction(value: Any, fallback: str = "neutral") -> str:
    s = str(value or "").strip().lower()
    if s in _VALID_DIRECTIONS:
        return s
    return fallback if fallback in _VALID_DIRECTIONS else "neutral"


def _coerce_horizon(value: Any, fallback: str = "quarter") -> str:
    s = str(value or "").strip().lower()
    if s in _VALID_HORIZONS:
        return s
    return fallback if fallback in _VALID_HORIZONS else "quarter"


def _mask_secret(value: str) -> str:
    if not value:
        return ""
    if len(value) <= 6:
        return "***"
    return f"{value[:3]}...{value[-3:]}"


def _is_local_endpoint(base_url: str) -> bool:
    try:
        host = (urlparse(base_url).hostname or "").lower()
    except Exception:
        return False
    return host in {"localhost", "127.0.0.1", "::1"}


def _extract_json_block(text: str) -> dict[str, Any] | None:
    cleaned = (text or "").strip()
    m = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", cleaned, re.DOTALL)
    candidate = m.group(1) if m else cleaned
    start = candidate.find("{")
    end = candidate.rfind("}")
    if start >= 0 and end > start:
        try:
            obj = json.loads(candidate[start : end + 1])
            if isinstance(obj, dict):
                return obj
        except json.JSONDecodeError:
            return None
    return None


def _format_error_obj(err_obj: dict[str, Any]) -> str:
    msg = str(err_obj.get("message") or "").strip()
    details = err_obj.get("details")
    if details:
        detail_str = json.dumps(details, ensure_ascii=False)
        msg = f"{msg} | details={detail_str}" if msg else detail_str
    return msg[:600]


def _extract_http_error_detail(raw_text: str) -> str:
    text = (raw_text or "").strip()
    if not text:
        return "empty response body"
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        return text[:400]
    if isinstance(parsed, list) and parsed:
        first = parsed[0]
        if isinstance(first, dict) and isinstance(first.get("error"), dict):
            msg = _format_error_obj(first["error"])
            if msg:
                return msg
    if isinstance(parsed, dict):
        err = parsed.get("error")
        if isinstance(err, dict):
            msg = _format_error_obj(err)
            if msg:
                return msg
        if isinstance(err, str) and err:
            return err[:400]
        if parsed.get("message"):
            return str(parsed["message"])[:400]
    return text[:400]


class ModelRouter:
    """Dual-tier model router (fast L2 gate + reasoning L3 analysis + optional embedding)."""

    def __init__(self, store: Storage, *, langfuse: Any | None = None) -> None:
        self._store = store
        self._langfuse = langfuse

    def _lf_gen(
        self,
        *,
        name: str,
        model: str,
        input_messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        step: int = 1,
        metadata: dict[str, Any] | None = None,
    ) -> Any:
        if self._langfuse is None:
            return nullcontext(None)
        return self._langfuse.observe_generation(
            name=name,
            model=model,
            input_messages=input_messages,
            tools=tools or (),
            step=step,
            metadata=metadata,
        )

    def _lf_span(
        self,
        *,
        name: str,
        input_data: Any = None,
        metadata: dict[str, Any] | None = None,
    ) -> Any:
        if self._langfuse is None:
            return nullcontext(None)
        return self._langfuse.observe_span(
            name=name,
            as_type="tool",
            input_data=input_data,
            metadata=metadata,
        )

    def get_config(self) -> ProviderConfig:
        saved = self._store.get_setting(PROVIDER_SETTINGS_KEY)
        if isinstance(saved, dict):
            normalized = dict(saved)
            for tier_key in _VALID_TIERS:
                if isinstance(normalized.get(tier_key), dict):
                    t_copy = dict(normalized[tier_key])
                    if t_copy.get("provider_type") == "mock":
                        t_copy["provider_type"] = "openai_compat"
                    normalized[tier_key] = t_copy
            try:
                return ProviderConfig(**normalized)
            except Exception:
                pass
        env_key = os.getenv("OPENAI_API_KEY", "").strip()
        env_base = os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1").strip()
        if env_key:
            return ProviderConfig(
                fast_model=ProviderTierConfig(
                    provider_type="openai_compat",
                    base_url=env_base,
                    api_key=env_key,
                    model=os.getenv("WOMBAT_FAST_MODEL", "gpt-4o-mini"),
                ),
                reasoning_model=ProviderTierConfig(
                    provider_type="openai_compat",
                    base_url=env_base,
                    api_key=env_key,
                    model=os.getenv("WOMBAT_REASONING_MODEL", "gpt-4o-mini"),
                ),
            )
        return ProviderConfig()

    def is_tier_configured(self, tier: ProviderTierConfig) -> bool:
        if not tier.base_url.strip() or not tier.model.strip():
            return False
        return bool(tier.api_key.strip()) or _is_local_endpoint(tier.base_url)

    def is_fast_configured(self) -> bool:
        return self.is_tier_configured(self.get_config().fast_model)

    def is_reasoning_configured(self) -> bool:
        return self.is_tier_configured(self.get_config().reasoning_model)

    def get_public_config(self) -> dict[str, Any]:
        cfg_obj = self.get_config()
        cfg = cfg_obj.model_dump()
        for tier_name in ("fast_model", "reasoning_model", "embedding_model"):
            tier_obj = getattr(cfg_obj, tier_name)
            raw_key = cfg[tier_name].get("api_key", "")
            cfg[tier_name]["api_key_configured"] = self.is_tier_configured(tier_obj)
            cfg[tier_name]["api_key"] = _mask_secret(raw_key)
        return cfg

    def update_config(self, payload: dict[str, Any]) -> ProviderConfig:
        current = self.get_config()
        merged = current.model_dump()
        for tier in ("fast_model", "reasoning_model", "embedding_model"):
            if tier in payload and isinstance(payload[tier], dict):
                incoming = dict(payload[tier])
                incoming.pop("api_key_configured", None)
                if "api_key" in incoming and ("..." in str(incoming["api_key"]) or incoming["api_key"] == "***"):
                    incoming["api_key"] = merged[tier]["api_key"]
                merged[tier].update(incoming)
            elif tier in payload and payload[tier] is not None:
                raise ValueError(f"Invalid config object for {tier}")
            if str(merged[tier].get("base_url") or "").strip():
                merged[tier]["base_url"] = validate_http_url(
                    str(merged[tier]["base_url"]), allow_private=True
                )
        if "auto_promote_impact" in payload:
            raw_promote = payload["auto_promote_impact"]
            if raw_promote is None or isinstance(raw_promote, bool):
                raise ValueError("auto_promote_impact must be an integer between 1 and 10")
            merged["auto_promote_impact"] = max(1, min(10, int(raw_promote)))
        if "auto_l2_score" in payload:
            merged["auto_l2_score"] = bool(payload["auto_l2_score"])
        if "auto_analyze" in payload:
            merged["auto_analyze"] = bool(payload["auto_analyze"])
        updated = ProviderConfig.model_validate(merged)
        self._store.set_setting(PROVIDER_SETTINGS_KEY, updated.model_dump())
        return updated

    def mode_label(self) -> str:
        cfg = self.get_config()
        if self.is_tier_configured(cfg.reasoning_model):
            return f"live:{cfg.reasoning_model.model}"
        return "unconfigured"

    def get_ui_locale(self) -> str:
        raw = str(self._store.get_setting("ui.locale", "en") or "en").strip().lower()
        return "zh" if raw.startswith("zh") else "en"

    def language_instruction(self) -> str:
        if self.get_ui_locale() == "zh":
            return "语言要求：所有自然语言输出（标题、要点、摘要、传导路径、facts 与表格）请使用简洁、清晰的简体中文。"
        return (
            "Language requirement: Write all natural-language output (headings, bullet points, "
            "summary, transmission_path, facts, and tables) in clear, concise English."
        )

    async def _call_chat_messages(
        self,
        tier: ProviderTierConfig,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        temperature: float = 0.2,
    ) -> dict[str, Any]:
        # Backwards-compat: if a test monkeypatched _call_chat directly, delegate cleanly.
        if "_call_chat" in self.__dict__ and "_call_chat_messages" not in self.__dict__:
            sys_content = "\n\n".join(str(m.get("content") or "") for m in messages if m.get("role") == "system")
            usr_content = "\n\n".join(str(m.get("content") or "") for m in messages if m.get("role") == "user")
            text = await self._call_chat(tier, sys_content, usr_content, temperature=temperature)
            return {"role": "assistant", "content": text}

        url = validate_http_url(tier.base_url, allow_private=True).rstrip("/") + "/chat/completions"
        headers = {"Content-Type": "application/json"}
        if tier.api_key:
            headers["Authorization"] = f"Bearer {tier.api_key}"
        body: dict[str, Any] = {
            "model": tier.model,
            "messages": messages,
        }
        if tools:
            body["tools"] = tools
            body["tool_choice"] = "auto"
        # Gemini 4 series uses fixed server-side sampling; omit temperature to avoid validation issues
        if not tier.model.strip().lower().startswith("gemini-4"):
            body["temperature"] = temperature
        async with httpx.AsyncClient(timeout=60.0) as client:
            resp = await client.post(url, headers=headers, json=body)
            if resp.status_code >= 400:
                detail = _extract_http_error_detail(resp.text)
                roles = [str(m.get("role") or "") for m in messages]
                logger.warning(
                    "LLM POST failed (%s %s, roles=%s, tools=%d, stream=False): %s",
                    resp.status_code,
                    tier.model,
                    roles,
                    len(tools or []),
                    detail,
                )
                raise RuntimeError(f"HTTP {resp.status_code} ({tier.model}): {detail}")
            data = resp.json()
            msg = dict(data["choices"][0]["message"])
            if isinstance(data.get("usage"), dict):
                msg["_usage"] = data["usage"]
            return msg

    async def _stream_chat_messages(
        self,
        tier: ProviderTierConfig,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        temperature: float = 0.4,
    ) -> AsyncIterator[dict[str, Any]]:
        """Stream OpenAI-compatible chat/completions chunks (thinking_delta, text_delta, message_done)."""
        if "_call_chat_messages" in self.__dict__ or "_call_chat" in self.__dict__:
            msg = await self._call_chat_messages(tier, messages, tools=tools, temperature=temperature)
            txt = str(msg.get("content") or "")
            if txt:
                yield {"type": "text_delta", "delta": txt}
            yield {"type": "message_done", "message": msg}
            return

        url = validate_http_url(tier.base_url, allow_private=True).rstrip("/") + "/chat/completions"
        headers = {"Content-Type": "application/json"}
        if tier.api_key:
            headers["Authorization"] = f"Bearer {tier.api_key}"
        body: dict[str, Any] = {
            "model": tier.model,
            "messages": messages,
            "stream": True,
        }
        if tools:
            body["tools"] = tools
            body["tool_choice"] = "auto"
        if not tier.model.strip().lower().startswith("gemini-4"):
            body["temperature"] = temperature

        content_parts: list[str] = []
        tc_acc: dict[int, dict[str, Any]] = {}
        delta_extra_content: Any = None
        stream_usage: dict[str, Any] | None = None

        async with httpx.AsyncClient(timeout=90.0) as client:
            async with client.stream("POST", url, headers=headers, json=body) as resp:
                if resp.status_code >= 400:
                    raw_err = (await resp.aread()).decode("utf-8", errors="replace")
                    detail = _extract_http_error_detail(raw_err)
                    roles = [str(m.get("role") or "") for m in messages]
                    tc_summary = [
                        {
                            "asst_has_extra": m.get("extra_content") is not None,
                            "tc_count": len(m.get("tool_calls") or []),
                            "tc_has_extra": [bool(tc.get("extra_content")) for tc in (m.get("tool_calls") or [])],
                            "tc_ids": [str(tc.get("id") or "") for tc in (m.get("tool_calls") or [])],
                        }
                        for m in messages
                        if m.get("role") == "assistant" and m.get("tool_calls")
                    ]
                    logger.warning(
                        "LLM stream failed (%s %s, roles=%s, tools=%d, tc_summary=%s, stream=True): %s",
                        resp.status_code,
                        tier.model,
                        roles,
                        len(tools or []),
                        tc_summary,
                        detail,
                    )
                    raise RuntimeError(f"HTTP {resp.status_code} ({tier.model}): {detail}")
                ctype = (resp.headers.get("content-type") or "").lower()
                if "application/json" in ctype:
                    raw_bytes = await resp.aread()
                    data = json.loads(raw_bytes.decode("utf-8"))
                    msg = dict(data["choices"][0]["message"])
                    if isinstance(data.get("usage"), dict):
                        msg["_usage"] = data["usage"]
                    txt = str(msg.get("content") or "")
                    if txt:
                        yield {"type": "text_delta", "delta": txt}
                    yield {"type": "message_done", "message": msg}
                    return

                async for line in resp.aiter_lines():
                    s = line.strip()
                    if not s or not s.startswith("data:"):
                        continue
                    data_str = s[5:].strip()
                    if data_str == "[DONE]":
                        break
                    try:
                        chunk = json.loads(data_str)
                    except json.JSONDecodeError:
                        continue
                    if isinstance(chunk.get("usage"), dict):
                        stream_usage = chunk["usage"]
                    choices = chunk.get("choices") or []
                    if not choices:
                        continue
                    delta = choices[0].get("delta") or {}

                    thinking = delta.get("reasoning_content") or delta.get("reasoning")
                    if isinstance(thinking, str) and thinking:
                        yield {"type": "thinking_delta", "delta": thinking}

                    text_delta = delta.get("content")
                    if isinstance(text_delta, str) and text_delta:
                        content_parts.append(text_delta)
                        yield {"type": "text_delta", "delta": text_delta}

                    if delta.get("extra_content") is not None:
                        delta_extra_content = delta["extra_content"]

                    for tc_delta in delta.get("tool_calls") or []:
                        if not isinstance(tc_delta, dict):
                            continue
                        raw_idx = tc_delta.get("index")
                        tc_id_d = str(tc_delta.get("id") or "")
                        if raw_idx is not None:
                            idx = int(raw_idx)
                        elif tc_id_d:
                            matched = next(
                                (k for k, v in tc_acc.items() if v.get("id") == tc_id_d),
                                None,
                            )
                            idx = matched if matched is not None else len(tc_acc)
                        else:
                            idx = len(tc_acc)
                        slot = tc_acc.setdefault(
                            idx,
                            {
                                "id": "",
                                "type": "function",
                                "function": {"name": "", "arguments": ""},
                            },
                        )
                        if tc_id_d:
                            slot["id"] = tc_id_d
                        extra_d = tc_delta.get("extra_content")
                        if extra_d:
                            slot["extra_content"] = extra_d
                        fn_d = tc_delta.get("function") or {}
                        if fn_d.get("name"):
                            slot["function"]["name"] += str(fn_d["name"])
                        if fn_d.get("arguments"):
                            slot["function"]["arguments"] += str(fn_d["arguments"])

        content_text = "".join(content_parts)
        assembled: dict[str, Any] = {
            "role": "assistant",
            "content": content_text if content_text else (None if tc_acc else ""),
        }
        if delta_extra_content is not None:
            assembled["extra_content"] = delta_extra_content
        if tc_acc:
            assembled["tool_calls"] = [tc_acc[i] for i in sorted(tc_acc.keys())]
        if stream_usage:
            assembled["_usage"] = stream_usage
        yield {"type": "message_done", "message": assembled}

    async def _call_chat(
        self,
        tier: ProviderTierConfig,
        system_prompt: str,
        user_prompt: str,
        temperature: float = 0.2,
    ) -> str:
        msg = await self._call_chat_messages(
            tier,
            [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            temperature=temperature,
        )
        msg.pop("_usage", None)
        return str(msg.get("content") or "")

    async def test_connection(self, tier_name: str = "reasoning_model") -> dict[str, Any]:
        if tier_name not in _VALID_TIERS:
            raise ValueError(f"Invalid provider tier '{tier_name}'; expected one of {sorted(_VALID_TIERS)}")
        cfg = self.get_config()
        tier = getattr(cfg, tier_name)
        if not self.is_tier_configured(tier):
            return {
                "ok": False,
                "mode": "unconfigured",
                "message": "API key not configured. Enter Base URL, Model, and API Key (or localhost URL for Ollama).",
            }
        try:
            if tier_name == "embedding_model":
                vec = await self.embed_text("ping")
                if not vec:
                    return {"ok": False, "mode": tier.model, "message": "Embedding request returned empty vector"}
                return {"ok": True, "mode": tier.model, "message": f"Connected: embedding dim={len(vec)}"}
            reply = await self._call_chat(
                tier,
                "Reply with exactly OK.",
                "Ping",
                temperature=0.0,
            )
            return {"ok": True, "mode": tier.model, "message": f"Connected: {reply.strip()[:40]}"}
        except Exception as exc:
            return {"ok": False, "mode": tier.model, "message": f"Connection failed: {exc}"}

    async def embed_text(self, text: str) -> list[float] | None:
        cfg = self.get_config()
        tier = cfg.embedding_model
        if not self.is_tier_configured(tier):
            return None
        url = validate_http_url(tier.base_url, allow_private=True).rstrip("/") + "/embeddings"
        headers = {"Content-Type": "application/json"}
        if tier.api_key:
            headers["Authorization"] = f"Bearer {tier.api_key}"
        try:
            async with httpx.AsyncClient(timeout=20.0) as client:
                resp = await client.post(
                    url,
                    headers=headers,
                    json={"model": tier.model, "input": text[:4000]},
                )
                resp.raise_for_status()
                data = resp.json()
                return [float(x) for x in data["data"][0]["embedding"]]
        except Exception:
            return None

    async def gate_event(
        self,
        *,
        symbol: str,
        title: str,
        summary: str,
        event_type: str,
        kill_switch: str,
    ) -> dict[str, Any]:
        """L2 fast noise gate: uses fast_model if configured, otherwise deterministic rule scoring."""
        cfg = self.get_config()
        if self.is_tier_configured(cfg.fast_model):
            sys_prompt = (
                "你是金融新闻降噪过滤器。仅返回严格 JSON："
                '{"impact_score":1-10,"direction":"bullish|bearish|neutral|mixed",'
                '"horizon":"noise|quarter|structural","thesis_collision":true/false,"summary":"一句话摘要"}'
            )
            usr_prompt = (
                f"标的: {symbol}\n类型: {event_type}\n标题: {title}\n摘要: {summary}\n"
                f"用户证伪红线: {kill_switch or '未设置'}"
            )
            try:
                with self._lf_gen(
                    name="wombat_watcher.l2_gate",
                    model=cfg.fast_model.model,
                    input_messages=[{"role": "system", "content": sys_prompt}, {"role": "user", "content": usr_prompt}],
                    metadata={"symbol": symbol, "event_type": event_type},
                ) as gen:
                    raw = await self._call_chat(cfg.fast_model, sys_prompt, usr_prompt, temperature=0.1)
                    if gen is not None:
                        gen.complete(output=raw)
                parsed = _extract_json_block(raw)
                if parsed:
                    return {
                        "impact_score": max(1, min(10, int(parsed.get("impact_score", 5)))),
                        "direction": _coerce_direction(parsed.get("direction"), "neutral"),
                        "horizon": _coerce_horizon(parsed.get("horizon"), "quarter"),
                        "thesis_collision": bool(parsed.get("thesis_collision", False)),
                        "summary": str(parsed.get("summary") or summary or title),
                    }
            except Exception:
                pass

        return self._heuristic_gate(title=title, summary=summary, event_type=event_type)

    def _heuristic_gate(self, *, title: str, summary: str, event_type: str) -> dict[str, Any]:
        blob = f"{title} {summary}".lower()
        noise_kw = ["wallpaper", "壁纸", "top 10 memes", "trivia", "盘点", "八卦", "coupon"]
        high_kw = [
            "earnings", "guidance", "8-k", "10-k", "10-q", "sec", "fomc", "cpi", "pce",
            "nonfarm", "payroll", "rate cut", "rate hike", "tariffs", "export", "antitrust",
            "财报", "指引", "降息", "加息", "议息", "非农", "通胀", "良率", "反垄断", "capex",
            "cowos", "18a", "yield", "美债", "跌破", "突破", "异动", "触发",
        ]
        bull_kw = ["beat", "raise", "upgrade", "surge", "expand", "上调", "超预期", "增长", "回升", "扩产", "突破"]
        bear_kw = [
            "miss", "cut", "downgrade", "probe", "lawsuit", "delay", "underperform",
            "下调", "不及预期", "下滑", "延期", "负值", "亏损", "跌破", "反垄断", "承压",
        ]

        score = 5
        horizon: SignalHorizon = "quarter"
        if event_type in {"macro", "filing", "price_trigger"}:
            score = 8
            horizon = "structural" if event_type in {"macro", "filing"} else "quarter"
        elif any(k in blob for k in noise_kw):
            score = 2
            horizon = "noise"
        elif any(k in blob for k in high_kw):
            score = 7
            horizon = "structural" if any(k in blob for k in ["8-k", "10-k", "fomc", "capex", "反垄断", "18a"]) else "quarter"

        bull_hit = sum(1 for k in bull_kw if k in blob)
        bear_hit = sum(1 for k in bear_kw if k in blob)
        direction: SignalDirection = "neutral"
        if bull_hit > 0 and bear_hit > 0:
            direction = "mixed"
        elif bull_hit > bear_hit:
            direction = "bullish"
        elif bear_hit > bull_hit:
            direction = "bearish"

        collision = bear_hit >= 2 or any(k in blob for k in ["证伪", "延期", "下调 capex", "跌破", "毛利率"])
        if collision and score < 8:
            score = 8
        return {
            "impact_score": score,
            "direction": direction,
            "horizon": horizon,
            "thesis_collision": collision,
            "summary": summary or title[:120],
        }

    async def deep_analyze(
        self,
        *,
        symbol: str,
        event_title: str,
        event_type: str,
        context_text: str,
        strategy: StrategyPack,
        valuation: ValuationResult | None,
        fallback_gate: dict[str, Any],
    ) -> dict[str, Any]:
        """L3 deep reasoning analysis using a real configured LLM endpoint."""
        cfg = self.get_config()
        if not self.is_tier_configured(cfg.reasoning_model):
            raise ProviderNotConfiguredError(
                "Reasoning model is not configured. Go to Plugins & Settings -> Model Router to set Base URL, Model, and API Key."
            )

        val_summary = "No valuation metrics available yet"
        if valuation and valuation.fair_value is not None:
            val_summary = (
                f"method={valuation.label} | formula={valuation.formula_used} | "
                f"price=${valuation.current_price} | fair_value=${valuation.fair_value} | "
                f"margin_of_safety={valuation.margin_of_safety_pct}% | zone={valuation.zone}"
            )

        sys_prompt = (
            "你是 Wombat Watcher 金融研究哨兵（只读研究分析，绝不给出自动交易指令或保证收益）。\n"
            f"当前分析策略：{strategy.name}\n"
            f"{strategy.lens_md[:3500]}\n\n"
            f"{self.language_instruction()}\n"
            "要求：严禁自行心算估值，必须直接引用提供的 Decimal 估值结果。\n"
            "只返回严格 JSON：\n"
            "{"
            '"impact_score":1-10,'
            '"direction":"bullish|bearish|neutral|mixed",'
            '"horizon":"noise|quarter|structural",'
            '"transmission_path":"简短传导路径",'
            '"thesis_collision":true/false,'
            '"summary":"一句精炼结论",'
            '"analysis_md":"结构化 Markdown 研判（结论速览/传导逻辑/估值与红线核查/待跟踪问题）",'
            '"facts":[{"fact_type":"metric|guidance|macro_print|catalyst|thesis_delta","label":"指标名","value_text":"结论值","numeric_value":null,"direction":"bullish|bearish|neutral|mixed"}]'
            "}"
        )
        usr_prompt = (
            f"标的: {symbol}\n事件类型: {event_type}\n事件标题: {event_title}\n"
            f"确定性估值结果: {val_summary}\n\n"
            f"三层上下文:\n{context_text[:5500]}"
        )
        with self._lf_gen(
            name="wombat_watcher.l3_deep_analyze",
            model=cfg.reasoning_model.model,
            input_messages=[{"role": "system", "content": sys_prompt}, {"role": "user", "content": usr_prompt}],
            metadata={"symbol": symbol, "event_type": event_type, "strategy_id": strategy.id},
        ) as gen:
            try:
                raw = await self._call_chat(cfg.reasoning_model, sys_prompt, usr_prompt, temperature=0.25)
            except Exception as exc:
                if gen is not None:
                    gen.complete(error=str(exc))
                raise
            if gen is not None:
                gen.complete(output=raw)
        parsed = _extract_json_block(raw)
        if not parsed or not parsed.get("analysis_md"):
            raise RuntimeError("Reasoning model returned invalid or empty JSON analysis payload")

        return {
            "impact_score": max(1, min(10, int(parsed.get("impact_score", fallback_gate["impact_score"])))),
            "direction": _coerce_direction(parsed.get("direction"), str(fallback_gate["direction"])),
            "horizon": _coerce_horizon(parsed.get("horizon"), str(fallback_gate["horizon"])),
            "transmission_path": str(parsed.get("transmission_path") or f"{event_type} -> {symbol}"),
            "thesis_collision": bool(parsed.get("thesis_collision", fallback_gate["thesis_collision"])),
            "summary": str(parsed.get("summary") or fallback_gate["summary"]),
            "analysis_md": str(parsed["analysis_md"]),
            "facts": list(parsed.get("facts") or []),
        }

    async def chat_reply(
        self,
        *,
        symbol: str,
        user_message: str,
        strategy: StrategyPack,
        context_text: str,
        valuation: ValuationResult | None,
    ) -> str:
        cfg = self.get_config()
        if not self.is_tier_configured(cfg.reasoning_model):
            raise ProviderNotConfiguredError(
                "Reasoning model is not configured. Go to Plugins & Settings -> Model Router to set Base URL, Model, and API Key."
            )
        sys_prompt = (
            f"你是 Wombat Watcher 的实时投资思考搭档，当前聚焦标的 {symbol}，使用策略「{strategy.name}」。\n"
            f"{strategy.lens_md[:2500]}\n"
            f"{self.language_instruction()}\n"
            "请用简洁、理性、尊重证据的语言与用户辩论或拆解问题；引用提供的 Decimal 估值和历史笔记，不给出下单指令。"
        )
        usr_prompt = f"三层上下文:\n{context_text[:5000]}\n\n用户提问/观点:\n{user_message}"
        return await self._call_chat(cfg.reasoning_model, sys_prompt, usr_prompt, temperature=0.4)

    def _combined_chat_tools(self, mcp: Any | None, builtin_tools: Any | None) -> tuple[list[dict[str, Any]] | None, bool]:
        specs: list[dict[str, Any]] = []
        if builtin_tools is not None:
            specs.extend(builtin_tools.openai_specs())
        use_mcp = mcp is not None and mcp.has_enabled_tools()
        if use_mcp:
            specs.extend(mcp.exposed_facade_tools())
        return (specs if specs else None), bool(specs)

    @staticmethod
    def _parse_tool_args(tc: dict[str, Any]) -> tuple[str, str, dict[str, Any]]:
        tc_id = str(tc.get("id") or "call_0")
        fn = tc.get("function") or {}
        fn_name = str(fn.get("name") or "")
        raw_args = fn.get("arguments")
        if isinstance(raw_args, str):
            try:
                args = json.loads(raw_args) if raw_args.strip() else {}
            except json.JSONDecodeError:
                args = {}
        elif isinstance(raw_args, dict):
            args = raw_args
        else:
            args = {}
        return tc_id, fn_name, args

    async def run_chat_turn(
        self,
        messages: list[dict[str, Any]],
        *,
        mcp: Any | None = None,
        builtin_tools: Any | None = None,
        pending_calls: list[dict[str, Any]] | None = None,
        tool_events: list[dict[str, Any]] | None = None,
        max_rounds: int = 6,
    ) -> dict[str, Any]:
        """Execute an AI chat turn with built-in research tools, deferred MCP search/call, and approval pauses."""
        cfg = self.get_config()
        if not self.is_tier_configured(cfg.reasoning_model):
            raise ProviderNotConfiguredError(
                "Reasoning model is not configured. Go to Plugins & Settings -> Model Router to set Base URL, Model, and API Key."
            )

        from app.harness.chat_tools import micro_compact_messages

        msgs = list(messages)
        events = list(tool_events or [])
        tool_call_counts: dict[str, int] = {}
        all_tools, has_tools = self._combined_chat_tools(mcp, builtin_tools)
        stubbed_simple = "_call_chat" in self.__dict__ and "_call_chat_messages" not in self.__dict__

        def _maybe_loop_hint(name: str, text: str) -> str:
            tool_call_counts[name] = tool_call_counts.get(name, 0) + 1
            if tool_call_counts[name] >= 3:
                return (
                    f"{text}\n"
                    "[System hint: You already have enough tool results. Stop calling tools and write your final answer now.]"
                )
            return text

        async def _drain_calls(calls: list[dict[str, Any]]) -> dict[str, Any] | None:
            for idx, tc in enumerate(calls):
                tc_id, fn_name, args = self._parse_tool_args(tc)
                if not tc.get("id"):
                    tc_id = f"call_{idx}"

                if builtin_tools is not None and builtin_tools.has_tool(fn_name):
                    t0 = time.monotonic()
                    try:
                        result_text = await builtin_tools.invoke(fn_name, args)
                        events.append({"kind": "builtin", "tool_name": fn_name, "ok": True, "duration_ms": int((time.monotonic() - t0) * 1000)})
                    except Exception as exc:
                        result_text = f"Tool error: {exc}"
                        events.append({"kind": "builtin", "tool_name": fn_name, "ok": False, "duration_ms": int((time.monotonic() - t0) * 1000)})
                    msgs.append({"role": "tool", "tool_call_id": tc_id, "name": fn_name, "content": _maybe_loop_hint(fn_name, result_text)})
                elif fn_name == "mcp_tool_search" and mcp is not None:
                    q = str(args.get("query") or "")
                    sid = args.get("server_id")
                    lim = int(args.get("limit") or 5)
                    hits = mcp.tool_search(q, server_id=str(sid) if sid else None, limit=lim)
                    events.append({"kind": "search", "tool_name": "mcp_tool_search", "query": q, "count": len(hits), "ok": True})
                    msgs.append({"role": "tool", "tool_call_id": tc_id, "name": fn_name, "content": json.dumps(hits, ensure_ascii=False)})
                elif fn_name == "mcp_call_tool" and mcp is not None:
                    target_tool = str(args.get("tool_name") or "").strip()
                    call_args = args.get("arguments") if isinstance(args.get("arguments"), dict) else {}
                    mode = mcp.get_approval_mode(target_tool)
                    server_id = target_tool.split(".", 1)[0] if "." in target_tool else ""
                    if mode == "confirm":
                        return {
                            "status": "needs_approval",
                            "pending_call": {
                                "tool_call_id": tc_id,
                                "server_id": server_id,
                                "tool_name": target_tool,
                                "arguments": call_args,
                            },
                            "remaining_calls": calls[idx + 1 :],
                            "messages": msgs,
                            "tool_events": events,
                        }
                    try:
                        result_text = await mcp.call_tool(target_tool, call_args)
                        events.append({"kind": "call", "tool_name": target_tool, "server_id": server_id, "ok": True})
                    except Exception as exc:
                        result_text = f"MCP tool call failed: {exc}"
                        events.append({"kind": "call", "tool_name": target_tool, "server_id": server_id, "ok": False})
                    msgs.append({"role": "tool", "tool_call_id": tc_id, "name": target_tool, "content": result_text})
                else:
                    msgs.append({
                        "role": "tool",
                        "tool_call_id": tc_id,
                        "name": fn_name,
                        "content": f"Unknown tool '{fn_name}'.",
                    })
            return None

        if (not has_tools or stubbed_simple) and not pending_calls:
            sys_content = "\n\n".join(str(m.get("content") or "") for m in msgs if m.get("role") == "system")
            usr_content = "\n\n".join(str(m.get("content") or "") for m in msgs if m.get("role") == "user")
            reply = await self._call_chat(cfg.reasoning_model, sys_content, usr_content, temperature=0.4)
            return {
                "status": "done",
                "content": reply.strip(),
                "messages": msgs,
                "tool_events": events,
            }

        if pending_calls:
            paused = await _drain_calls(list(pending_calls))
            if paused is not None:
                return paused

        for step_idx in range(max_rounds):
            compact_msgs = micro_compact_messages(msgs)
            with self._lf_gen(
                name="wombat_watcher.ai_chat.step",
                model=cfg.reasoning_model.model,
                input_messages=compact_msgs,
                tools=all_tools,
                step=step_idx + 1,
            ) as gen:
                try:
                    asst_msg = await self._call_chat_messages(
                        cfg.reasoning_model,
                        compact_msgs,
                        tools=all_tools,
                        temperature=0.4,
                    )
                except Exception as exc:
                    if gen is not None:
                        gen.complete(error=str(exc))
                    raise
                usage = asst_msg.pop("_usage", None)
                tcs = asst_msg.get("tool_calls") or []
                if gen is not None:
                    gen.complete(output=str(asst_msg.get("content") or ""), tool_calls=list(tcs), usage=usage)
            if not has_tools or not tcs:
                return {
                    "status": "done",
                    "content": str(asst_msg.get("content") or "").strip(),
                    "messages": msgs,
                    "tool_events": events,
                }
            msgs.append(asst_msg)
            paused = await _drain_calls(list(tcs))
            if paused is not None:
                return paused

        nudge_text = (
            "Tool-call limit reached for this turn. Stop calling tools and write a clear, "
            "structured final answer in the same language as the user's question based on the data gathered above."
        )
        final_msgs = micro_compact_messages(msgs) + [
            {"role": "user", "content": nudge_text}
        ]
        with self._lf_gen(
            name="wombat_watcher.ai_chat.final",
            model=cfg.reasoning_model.model,
            input_messages=final_msgs,
            step=max_rounds + 1,
        ) as gen:
            final_msg = await self._call_chat_messages(
                cfg.reasoning_model,
                final_msgs,
                tools=None,
                temperature=0.4,
            )
            usage = final_msg.pop("_usage", None)
            if gen is not None:
                gen.complete(output=str(final_msg.get("content") or ""), usage=usage)
        final_content = str(final_msg.get("content") or "").strip()
        if not final_content:
            sys_m = next((str(m.get("content") or "") for m in msgs if m.get("role") == "system"), "")
            usr_m = next((str(m.get("content") or "") for m in reversed(msgs) if m.get("role") == "user"), "")
            tool_snips = [
                f"[{m.get('name', 'tool')}] {str(m.get('content') or '')[:800]}"
                for m in msgs
                if m.get("role") == "tool"
            ][-6:]
            fallback_prompt = (
                f"User question: {usr_m}\n\nTool data summary:\n"
                + "\n\n".join(tool_snips)
                + "\n\nWrite a clear, structured final answer in the same language as the user's question based on the data above."
            )
            fallback_msg = await self._call_chat_messages(
                cfg.reasoning_model,
                [
                    {"role": "system", "content": sys_m},
                    {"role": "user", "content": fallback_prompt},
                ],
                tools=None,
                temperature=0.4,
            )
            final_content = str(fallback_msg.get("content") or "").strip()
        return {
            "status": "done",
            "content": final_content,
            "messages": msgs,
            "tool_events": events,
        }

    async def run_chat_turn_stream(
        self,
        messages: list[dict[str, Any]],
        *,
        mcp: Any | None = None,
        builtin_tools: Any | None = None,
        pending_calls: list[dict[str, Any]] | None = None,
        tool_events: list[dict[str, Any]] | None = None,
        max_rounds: int = 6,
    ) -> AsyncIterator[dict[str, Any]]:
        """Streaming version of run_chat_turn emitting thinking, text deltas, tool traces, and approval pauses."""
        cfg = self.get_config()
        if not self.is_tier_configured(cfg.reasoning_model):
            raise ProviderNotConfiguredError(
                "Reasoning model is not configured. Go to Plugins & Settings -> Model Router to set Base URL, Model, and API Key."
            )

        from app.harness.chat_tools import micro_compact_messages

        msgs = list(messages)
        events = list(tool_events or [])
        tool_call_counts: dict[str, int] = {}
        all_tools, has_tools = self._combined_chat_tools(mcp, builtin_tools)

        def _maybe_loop_hint_s(name: str, text: str) -> str:
            tool_call_counts[name] = tool_call_counts.get(name, 0) + 1
            if tool_call_counts[name] >= 3:
                return (
                    f"{text}\n"
                    "[System hint: You already have enough tool results. Stop calling tools and write your final answer now.]"
                )
            return text

        async def _execute_one_tool(tc: dict[str, Any], idx: int) -> AsyncIterator[dict[str, Any]]:
            tc_id, fn_name, args = self._parse_tool_args(tc)
            if not tc.get("id"):
                tc_id = f"call_{idx}"

            if builtin_tools is not None and builtin_tools.has_tool(fn_name):
                yield {"event": "tool_started", "id": tc_id, "kind": "builtin", "tool_name": fn_name}
                t0 = time.monotonic()
                with self._lf_span(name=f"tool.{fn_name}", input_data=args, metadata={"kind": "builtin"}) as sp:
                    try:
                        result_text = await builtin_tools.invoke(fn_name, args)
                        dur = int((time.monotonic() - t0) * 1000)
                        preview = result_text[:140].replace("\n", " ")
                        if sp is not None:
                            sp.set_output(result_text, metadata={"duration_ms": dur})
                        ev_rec = {"kind": "builtin", "tool_name": fn_name, "ok": True, "duration_ms": dur, "preview": preview}
                        events.append(ev_rec)
                        msgs.append({"role": "tool", "tool_call_id": tc_id, "name": fn_name, "content": _maybe_loop_hint_s(fn_name, result_text)})
                        yield {"event": "tool_completed", "id": tc_id, "status": "done", **ev_rec}
                    except Exception as exc:
                        dur = int((time.monotonic() - t0) * 1000)
                        result_text = f"Tool error: {exc}"
                        if sp is not None:
                            sp.set_output(result_text, error=str(exc), metadata={"duration_ms": dur})
                        ev_rec = {"kind": "builtin", "tool_name": fn_name, "ok": False, "duration_ms": dur, "preview": result_text[:140]}
                        events.append(ev_rec)
                        msgs.append({"role": "tool", "tool_call_id": tc_id, "name": fn_name, "content": result_text})
                        yield {"event": "tool_completed", "id": tc_id, "status": "error", **ev_rec}
                return

            if fn_name == "mcp_tool_search" and mcp is not None:
                q = str(args.get("query") or "")
                sid = args.get("server_id")
                lim = int(args.get("limit") or 5)
                yield {"event": "tool_started", "id": tc_id, "kind": "search", "tool_name": "mcp_tool_search", "query": q}
                t0 = time.monotonic()
                with self._lf_span(name="tool.mcp_tool_search", input_data=args, metadata={"kind": "search"}) as sp:
                    hits = mcp.tool_search(q, server_id=str(sid) if sid else None, limit=lim)
                    dur = int((time.monotonic() - t0) * 1000)
                    if sp is not None:
                        sp.set_output({"count": len(hits)}, metadata={"duration_ms": dur})
                ev_rec = {"kind": "search", "tool_name": "mcp_tool_search", "query": q, "count": len(hits), "ok": True, "duration_ms": dur}
                events.append(ev_rec)
                msgs.append({"role": "tool", "tool_call_id": tc_id, "name": fn_name, "content": json.dumps(hits, ensure_ascii=False)})
                yield {"event": "tool_completed", "id": tc_id, "status": "done", **ev_rec}
                return

            if fn_name == "mcp_call_tool" and mcp is not None:
                target_tool = str(args.get("tool_name") or "").strip()
                call_args = args.get("arguments") if isinstance(args.get("arguments"), dict) else {}
                mode = mcp.get_approval_mode(target_tool)
                server_id = target_tool.split(".", 1)[0] if "." in target_tool else ""
                if mode == "confirm":
                    yield {
                        "event": "_paused",
                        "pending_call": {
                            "tool_call_id": tc_id,
                            "server_id": server_id,
                            "tool_name": target_tool,
                            "arguments": call_args,
                        },
                    }
                    return
                yield {"event": "tool_started", "id": tc_id, "kind": "call", "tool_name": target_tool, "server_id": server_id}
                t0 = time.monotonic()
                with self._lf_span(name=f"tool.{target_tool}", input_data=call_args, metadata={"kind": "mcp", "server_id": server_id}) as sp:
                    try:
                        result_text = await mcp.call_tool(target_tool, call_args)
                        dur = int((time.monotonic() - t0) * 1000)
                        if sp is not None:
                            sp.set_output(result_text, metadata={"duration_ms": dur})
                        ev_rec = {"kind": "call", "tool_name": target_tool, "server_id": server_id, "ok": True, "duration_ms": dur, "preview": result_text[:140].replace("\n", " ")}
                        events.append(ev_rec)
                        msgs.append({"role": "tool", "tool_call_id": tc_id, "name": target_tool, "content": result_text})
                        yield {"event": "tool_completed", "id": tc_id, "status": "done", **ev_rec}
                    except Exception as exc:
                        dur = int((time.monotonic() - t0) * 1000)
                        result_text = f"MCP tool call failed: {exc}"
                        if sp is not None:
                            sp.set_output(result_text, error=str(exc), metadata={"duration_ms": dur})
                        ev_rec = {"kind": "call", "tool_name": target_tool, "server_id": server_id, "ok": False, "duration_ms": dur, "preview": result_text[:140]}
                        events.append(ev_rec)
                        msgs.append({"role": "tool", "tool_call_id": tc_id, "name": target_tool, "content": result_text})
                        yield {"event": "tool_completed", "id": tc_id, "status": "error", **ev_rec}
                return

            msgs.append({"role": "tool", "tool_call_id": tc_id, "name": fn_name, "content": f"Unknown tool '{fn_name}'."})

        if pending_calls:
            calls_list = list(pending_calls)
            for idx, tc in enumerate(calls_list):
                async for item in _execute_one_tool(tc, idx):
                    if item["event"] == "_paused":
                        yield {
                            "event": "needs_approval",
                            "pending_call": item["pending_call"],
                            "remaining_calls": calls_list[idx + 1 :],
                            "messages": msgs,
                            "tool_events": events,
                        }
                        return
                    yield item

        for step_idx in range(max_rounds):
            compact_msgs = micro_compact_messages(msgs)
            asst_msg: dict[str, Any] | None = None
            think_parts: list[str] = []
            with self._lf_gen(
                name="wombat_watcher.ai_chat.step",
                model=cfg.reasoning_model.model,
                input_messages=compact_msgs,
                tools=all_tools,
                step=step_idx + 1,
            ) as gen:
                try:
                    async for chunk in self._stream_chat_messages(
                        cfg.reasoning_model,
                        compact_msgs,
                        tools=all_tools,
                        temperature=0.4,
                    ):
                        if chunk["type"] == "thinking_delta":
                            think_parts.append(chunk["delta"])
                            yield {"event": "thinking_delta", "delta": chunk["delta"]}
                        elif chunk["type"] == "text_delta":
                            yield {"event": "text_delta", "delta": chunk["delta"]}
                        elif chunk["type"] == "message_done":
                            asst_msg = chunk["message"]
                except Exception as exc:
                    if gen is not None:
                        gen.complete(error=str(exc))
                    raise

                asst_msg = asst_msg or {"role": "assistant", "content": ""}
                usage = asst_msg.pop("_usage", None)
                tcs = asst_msg.get("tool_calls") or []
                if gen is not None:
                    gen.complete(
                        output=str(asst_msg.get("content") or ""),
                        thinking="".join(think_parts),
                        tool_calls=list(tcs),
                        usage=usage,
                    )
            if not has_tools or not tcs:
                yield {
                    "event": "done",
                    "content": str(asst_msg.get("content") or "").strip(),
                    "messages": msgs,
                    "tool_events": events,
                }
                return
            msgs.append(asst_msg)
            calls_list = list(tcs)
            for idx, tc in enumerate(calls_list):
                async for item in _execute_one_tool(tc, idx):
                    if item["event"] == "_paused":
                        yield {
                            "event": "needs_approval",
                            "pending_call": item["pending_call"],
                            "remaining_calls": calls_list[idx + 1 :],
                            "messages": msgs,
                            "tool_events": events,
                        }
                        return
                    yield item

        nudge_text = (
            "Tool-call limit reached for this turn. Stop calling tools and write a clear, "
            "structured final answer in the same language as the user's question based on the data gathered above."
        )
        final_msgs = micro_compact_messages(msgs) + [
            {"role": "user", "content": nudge_text}
        ]
        final_parts: list[str] = []
        final_done_msg: dict[str, Any] | None = None
        async for chunk in self._stream_chat_messages(
            cfg.reasoning_model,
            final_msgs,
            tools=None,
            temperature=0.4,
        ):
            if chunk["type"] == "thinking_delta":
                yield {"event": "thinking_delta", "delta": chunk["delta"]}
            elif chunk["type"] == "text_delta":
                final_parts.append(chunk["delta"])
                yield {"event": "text_delta", "delta": chunk["delta"]}
            elif chunk["type"] == "message_done":
                final_done_msg = chunk["message"]
        final_text = "".join(final_parts).strip()
        if not final_text and final_done_msg:
            final_text = str(final_done_msg.get("content") or "").strip()
        if not final_text:
            sys_m = next((str(m.get("content") or "") for m in msgs if m.get("role") == "system"), "")
            usr_m = next((str(m.get("content") or "") for m in reversed(msgs) if m.get("role") == "user"), "")
            tool_snips = [
                f"[{m.get('name', 'tool')}] {str(m.get('content') or '')[:800]}"
                for m in msgs
                if m.get("role") == "tool"
            ][-6:]
            fallback_prompt = (
                f"User question: {usr_m}\n\nTool data summary:\n"
                + "\n\n".join(tool_snips)
                + "\n\nWrite a clear, structured final answer in the same language as the user's question based on the data above."
            )
            fallback_msg = await self._call_chat_messages(
                cfg.reasoning_model,
                [
                    {"role": "system", "content": sys_m},
                    {"role": "user", "content": fallback_prompt},
                ],
                tools=None,
                temperature=0.4,
            )
            final_text = str(fallback_msg.get("content") or "").strip()
            if final_text:
                yield {"event": "text_delta", "delta": final_text}
        yield {
            "event": "done",
            "content": final_text,
            "messages": msgs,
            "tool_events": events,
        }

from __future__ import annotations

import json
from typing import Any

from app.harness.financial_math import compute_position_stats, evaluate_valuation
from app.harness.models import ValuationSpec
from app.plugins.strategies import StrategyRegistry
from app.storage.base import Storage

_CLEARED_PREFIX = "[tool_output_cleared "
_MAX_TOOL_OUTPUT_CHARS = 8000


def micro_compact_messages(
    messages: list[dict[str, Any]],
    *,
    max_history_messages: int = 24,
    keep_recent_tools: int = 2,
    min_tool_chars: int = 500,
) -> list[dict[str, Any]]:
    """Lightweight context governor inspired by wombat's ContextGovernor.

    1) Preserves the leading system prompt.
    2) Bounds non-system history without stranding an orphan role='tool' message.
    3) Clears bulky older tool outputs while preserving tool_call_id protocol integrity.
    """
    if not messages:
        return []

    head: list[dict[str, Any]] = []
    body: list[dict[str, Any]] = []
    if messages[0].get("role") == "system":
        head = [dict(messages[0])]
        body = [dict(m) for m in messages[1:]]
    else:
        body = [dict(m) for m in messages]

    # Bound length while keeping first user message (pinned goal) + recent tail
    if len(body) > max_history_messages:
        keep_first = 1 if body and body[0].get("role") == "user" else 0
        tail_len = max(2, max_history_messages - keep_first)
        tail = body[-tail_len:]
        # Never strand an orphan role='tool' message at the front of the tail
        while tail and tail[0].get("role") == "tool":
            tail.pop(0)
        body = (body[:keep_first] + tail) if keep_first else tail

    # Tier-1 Micro-Compact: shrink old verbose tool payloads, keep recent ones intact
    tool_indices = [idx for idx, m in enumerate(body) if m.get("role") == "tool"]
    if len(tool_indices) > keep_recent_tools:
        for idx in tool_indices[:-keep_recent_tools]:
            raw = str(body[idx].get("content") or "")
            if len(raw) <= min_tool_chars or raw.startswith(_CLEARED_PREFIX):
                continue
            body[idx]["content"] = (
                f"{_CLEARED_PREFIX}orig_chars={len(raw)}; already processed in earlier turn]"
            )

    return head + body


def _json_clip(payload: Any) -> str:
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    if len(text) > _MAX_TOOL_OUTPUT_CHARS:
        return text[:_MAX_TOOL_OUTPUT_CHARS] + "\n...[truncated]"
    return text


_BUILTIN_SPECS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "search_local_memory",
            "description": (
                "Search local SQLite FTS5 memory across thought notes, action journal, "
                "extracted analysis facts, and analyzed signals."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Search keywords"},
                    "symbol": {"type": "string", "description": "Optional ticker filter (e.g. NVDA)"},
                    "limit": {"type": "integer", "description": "Max hits to return (1-15, default 8)"},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_portfolio_overview",
            "description": (
                "Return read-only overview of all holdings (shares, avg cost, market value, "
                "unrealized P&L, weight %, realized P&L) and watched tickers grouped by category."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "include_watching": {
                        "type": "boolean",
                        "description": "Include watched (non-holding) tickers grouped by category (default true)",
                    }
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_ticker_snapshot",
            "description": (
                "Inspect any ticker's full snapshot (price, position stats, financial metrics, "
                "thesis, exit/red flags, recent key facts, and recent trade journal entries) "
                "for cross-ticker comparison."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "symbol": {"type": "string", "description": "Ticker symbol (e.g. AMD, MSFT, TSM)"},
                },
                "required": ["symbol"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_recent_signals",
            "description": "List recent news/filing/macro signals with impact score, direction, and collision flags.",
            "parameters": {
                "type": "object",
                "properties": {
                    "symbol": {"type": "string", "description": "Optional ticker filter"},
                    "min_impact": {"type": "integer", "description": "Minimum impact score (1-10)"},
                    "limit": {"type": "integer", "description": "Max signals to return (1-20)"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_macro_calendar",
            "description": "List tracked macro indicators (latest/previous/next dates) and upcoming calendar releases.",
            "parameters": {
                "type": "object",
                "properties": {
                    "limit": {"type": "integer", "description": "Max items to return (1-30)"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "calc_valuation_scenario",
            "description": (
                "Run deterministic Decimal valuation stress-testing for a ticker using its default "
                "strategy formula or a custom formula/parameter/metric override."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "symbol": {"type": "string", "description": "Ticker symbol"},
                    "formula": {"type": "string", "description": "Optional valuation formula override"},
                    "fallback_formula": {"type": "string", "description": "Optional fallback formula"},
                    "params": {
                        "type": "string",
                        "description": "Optional JSON object string of formula param overrides, e.g. '{\"mult\": 25}'",
                    },
                    "metric_overrides": {
                        "type": "string",
                        "description": "Optional JSON object string of hypothetical metric overrides, e.g. '{\"fcf_per_share\": 5.0}'",
                    },
                    "price_override": {"type": "number", "description": "Optional hypothetical share price"},
                },
                "required": ["symbol"],
            },
        },
    },
]

_BUILTIN_TOOL_NAMES = {s["function"]["name"] for s in _BUILTIN_SPECS}


class ChatToolbox:
    """Read-only built-in research tools for AI Chat (zero trading or mutation capability)."""

    def __init__(self, store: Storage, strategies: StrategyRegistry) -> None:
        self._store = store
        self._strategies = strategies

    def openai_specs(self) -> list[dict[str, Any]]:
        return list(_BUILTIN_SPECS)

    def has_tool(self, name: str) -> bool:
        return name in _BUILTIN_TOOL_NAMES

    async def invoke(self, name: str, arguments: dict[str, Any] | None = None) -> str:
        args = arguments if isinstance(arguments, dict) else {}
        if name == "search_local_memory":
            query = str(args.get("query") or "").strip()
            symbol = str(args.get("symbol")).upper().strip() if args.get("symbol") else None
            limit = max(1, min(15, int(args.get("limit") or 8)))
            hits = self._store.search_fts(query, symbol=symbol, limit=limit) if query else []
            return _json_clip(
                {
                    "query": query,
                    "symbol": symbol,
                    "hits": [
                        {
                            "doc_type": h.get("doc_type"),
                            "symbol": h.get("symbol"),
                            "title": h.get("title"),
                            "content": str(h.get("content") or "")[:360],
                        }
                        for h in hits
                    ],
                }
            )

        if name == "get_portfolio_overview":
            tickers = self._store.list_tickers()
            holdings: list[dict[str, Any]] = []
            watching_by_cat: dict[str, list[str]] = {}
            total_mv = 0.0
            total_cost = 0.0
            total_unreal = 0.0
            total_realized = 0.0
            for tk in tickers:
                total_realized += float(tk.realized_pnl or 0.0)
                if (tk.shares or 0.0) > 0:
                    st = compute_position_stats(tk.cost_basis, tk.shares, tk.last_price)
                    mv = float(st.get("market_value") or 0.0)
                    cv = float(st.get("cost_value") or 0.0)
                    unr = float(st.get("unrealized_pnl") or 0.0)
                    total_mv += mv
                    total_cost += cv
                    total_unreal += unr
                    holdings.append(
                        {
                            "symbol": tk.symbol,
                            "name": tk.name,
                            "sector": tk.sector,
                            "category": tk.category or "Uncategorized",
                            "shares": tk.shares,
                            "cost_basis": tk.cost_basis,
                            "last_price": tk.last_price,
                            "intraday_change_pct": tk.intraday_change_pct,
                            "market_value": round(mv, 2),
                            "unrealized_pnl": round(unr, 2),
                            "return_pct": st.get("return_pct"),
                            "realized_pnl": round(float(tk.realized_pnl or 0.0), 2),
                        }
                    )
                else:
                    cat = tk.category or "Uncategorized"
                    watching_by_cat.setdefault(cat, []).append(tk.symbol)
            for h in holdings:
                h["weight_pct"] = round((h["market_value"] / total_mv) * 100.0, 2) if total_mv > 0 else 0.0
            holdings.sort(key=lambda x: -x["market_value"])
            return _json_clip(
                {
                    "summary": {
                        "total_market_value": round(total_mv, 2),
                        "total_cost_value": round(total_cost, 2),
                        "total_unrealized_pnl": round(total_unreal, 2),
                        "total_realized_pnl": round(total_realized, 2),
                        "holdings_count": len(holdings),
                    },
                    "holdings": holdings,
                    "watching_by_category": watching_by_cat,
                }
            )

        if name == "get_ticker_snapshot":
            sym = str(args.get("symbol") or "").upper().strip()
            tk = self._store.get_ticker(sym)
            if not tk:
                return _json_clip({"error": f"Ticker not found: {sym}"})
            pos = compute_position_stats(tk.cost_basis, tk.shares, tk.last_price)
            facts = self._store.list_analysis_facts(sym, limit=6)
            actions = self._store.list_action_entries(sym, limit=5)
            return _json_clip(
                {
                    "symbol": tk.symbol,
                    "name": tk.name,
                    "status": tk.status,
                    "sector": tk.sector,
                    "category": tk.category,
                    "last_price": tk.last_price,
                    "intraday_change_pct": tk.intraday_change_pct,
                    "position": {
                        "shares": tk.shares,
                        "cost_basis": tk.cost_basis,
                        "realized_pnl": tk.realized_pnl,
                        **pos,
                    },
                    "metrics": tk.metrics,
                    "thesis": tk.thesis,
                    "kill_switch": tk.kill_switch,
                    "recent_facts": [
                        {
                            "observed_at": f.observed_at[:10],
                            "type": f.fact_type,
                            "label": f.label,
                            "value": f.value_text,
                            "direction": f.direction,
                        }
                        for f in facts
                    ],
                    "recent_actions": [
                        {
                            "executed_at": a.executed_at[:10],
                            "action_type": a.action_type,
                            "shares": a.shares,
                            "price": a.price,
                            "rationale": a.rationale[:160],
                        }
                        for a in actions
                    ],
                }
            )

        if name == "get_recent_signals":
            sym = str(args.get("symbol")).upper().strip() if args.get("symbol") else None
            min_imp = max(1, min(10, int(args.get("min_impact") or 1)))
            limit = max(1, min(20, int(args.get("limit") or 10)))
            sigs = self._store.list_signals(symbol=sym, min_impact=min_imp, limit=limit)
            return _json_clip(
                {
                    "count": len(sigs),
                    "signals": [
                        {
                            "symbol": s.symbol,
                            "event_title": s.event_title,
                            "impact_score": s.impact_score,
                            "direction": s.direction,
                            "thesis_collision": s.thesis_collision,
                            "summary": s.summary,
                            "source_id": s.source_id,
                            "created_at": s.created_at,
                        }
                        for s in sigs
                    ],
                }
            )

        if name == "get_macro_calendar":
            limit = max(1, min(30, int(args.get("limit") or 15)))
            subs = self._store.list_macro_subscriptions()[:limit]
            cal = self._store.get_setting("macro.upcoming_calendar", [])
            if not isinstance(cal, list):
                cal = []
            return _json_clip(
                {
                    "subscriptions": [
                        {
                            "macro_id": m.macro_id,
                            "name": m.name,
                            "enabled": m.enabled,
                            "actual_value": m.actual_value,
                            "consensus_value": m.consensus_value,
                            "previous_value": m.previous_value,
                            "unit": m.unit,
                            "next_release_at": m.next_release_at,
                        }
                        for m in subs
                    ],
                    "calendar_releases": cal[:limit],
                }
            )

        if name == "calc_valuation_scenario":
            sym = str(args.get("symbol") or "").upper().strip()
            tk = self._store.get_ticker(sym)
            if not tk:
                return _json_clip({"error": f"Ticker not found: {sym}"})
            strat = self._strategies.get(tk.default_strategy_id)
            base_spec = strat.valuation
            merged_params = dict(base_spec.params or {})
            raw_params = args.get("params")
            if isinstance(raw_params, str) and raw_params.strip():
                try:
                    raw_params = json.loads(raw_params)
                except json.JSONDecodeError:
                    raw_params = None
            if isinstance(raw_params, dict):
                for k, v in raw_params.items():
                    if isinstance(v, (int, float)) and not isinstance(v, bool):
                        merged_params[str(k)] = float(v)
            spec = ValuationSpec(
                method=base_spec.method,
                label=base_spec.label,
                formula=str(args.get("formula") or base_spec.formula),
                fallback_formula=str(
                    args["fallback_formula"]
                    if "fallback_formula" in args and args["fallback_formula"] is not None
                    else (base_spec.fallback_formula or "")
                ) or None,
                params=merged_params,
                undervalued_mos_pct=base_spec.undervalued_mos_pct,
                overvalued_mos_pct=base_spec.overvalued_mos_pct,
            )
            merged_metrics = dict(tk.metrics or {})
            raw_overrides = args.get("metric_overrides")
            if isinstance(raw_overrides, str) and raw_overrides.strip():
                try:
                    raw_overrides = json.loads(raw_overrides)
                except json.JSONDecodeError:
                    raw_overrides = None
            if isinstance(raw_overrides, dict):
                for k, v in raw_overrides.items():
                    if isinstance(v, (int, float)) and not isinstance(v, bool):
                        merged_metrics[str(k)] = float(v)
            price_ov = args.get("price_override")
            current_price = float(price_ov) if isinstance(price_ov, (int, float)) and not isinstance(price_ov, bool) else tk.last_price
            script_path = None if args.get("formula") else self._strategies.get_custom_script_path(strat.id)
            res = evaluate_valuation(
                spec,
                merged_metrics,
                symbol=tk.symbol,
                strategy_id=strat.id,
                current_price=current_price,
                custom_script_path=script_path,
                ignore_manual_override=True,
            )
            return _json_clip(
                {
                    "symbol": tk.symbol,
                    "strategy_id": strat.id,
                    "current_price": current_price,
                    "metrics_used": merged_metrics,
                    "params_used": merged_params,
                    "result": res.model_dump(),
                }
            )

        return _json_clip({"error": f"Unknown built-in tool: {name}"})

from __future__ import annotations

import asyncio
import json
import uuid
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from app.harness.financial_math import compute_position_stats
from app.harness.models import EntityLink, PriceTrigger, TickerProfile, TickerStatus, TriggerRuleType
from app.runtime import AppRuntime

router = APIRouter(prefix="/api", tags=["watchlist"])


def _rt(req: Request) -> AppRuntime:
    return req.app.state.runtime


def _portfolio_basis_value(stats: dict[str, float | None]) -> float:
    mv = stats.get("market_value")
    if mv is not None and mv > 0:
        return mv
    cv = stats.get("cost_value")
    if cv is not None and cv > 0:
        return cv
    return 0.0


def _enrich_ticker(
    rt: AppRuntime,
    profile: TickerProfile,
    *,
    total_portfolio_value: float | None = None,
) -> TickerProfile:
    strategy = rt.strategies.get(profile.default_strategy_id)
    profile.links = rt.store.list_entity_links(profile.symbol)
    profile.valuation = rt.sentinel.context_builder.compute_valuation(profile.symbol, strategy)
    stats = compute_position_stats(
        profile.cost_basis,
        profile.shares,
        profile.last_price,
        realized_pnl=profile.realized_pnl,
    )
    if total_portfolio_value is None:
        all_tickers = rt.store.list_tickers()
        total_portfolio_value = sum(
            _portfolio_basis_value(
                compute_position_stats(t.cost_basis, t.shares, t.last_price, realized_pnl=t.realized_pnl)
            )
            for t in all_tickers
            if (t.shares or 0) > 0
        )
    basis_val = _portfolio_basis_value(stats) if (profile.shares or 0) > 0 else 0.0
    if total_portfolio_value > 0 and basis_val > 0:
        stats["weight_pct"] = round((basis_val / total_portfolio_value) * 100.0, 2)
    profile.position_stats = stats
    return profile


_CATEGORIES_KEY = "watchlist.categories"


def _list_categories(rt: AppRuntime) -> list[str]:
    saved = rt.store.get_setting(_CATEGORIES_KEY)
    out: list[str] = []
    seen: set[str] = set()
    if isinstance(saved, list):
        for item in saved:
            name = str(item or "").strip()
            if name and name not in seen:
                out.append(name)
                seen.add(name)
    for t in rt.store.list_tickers():
        cat = (t.category or "").strip()
        if cat and cat not in seen:
            out.append(cat)
            seen.add(cat)
    return out


def _ensure_category_saved(rt: AppRuntime, name: str) -> None:
    clean = name.strip()
    if not clean:
        return
    saved = rt.store.get_setting(_CATEGORIES_KEY)
    items = [str(x).strip() for x in saved if str(x or "").strip()] if isinstance(saved, list) else []
    if clean not in items:
        items.append(clean)
        rt.store.set_setting(_CATEGORIES_KEY, items)


class CategoryCreateRequest(BaseModel):
    name: str


class TickerCreateRequest(BaseModel):
    symbol: str
    name: str = ""
    status: TickerStatus = "watching"
    sector: str = ""
    category: str = ""
    news_enabled: bool = True
    default_strategy_id: str = "fundamental-core"
    cost_basis: float | None = None
    shares: float | None = None
    realized_pnl: float = 0.0
    target_weight_pct: float | None = None
    thesis: str = ""
    kill_switch: str = ""
    last_price: float | None = None
    metrics: dict[str, float] = Field(default_factory=dict)
    auto_fill: bool = False


class TickerPatchRequest(BaseModel):
    name: str | None = None
    status: TickerStatus | None = None
    sector: str | None = None
    category: str | None = None
    news_enabled: bool | None = None
    default_strategy_id: str | None = None
    cost_basis: float | None = None
    shares: float | None = None
    realized_pnl: float | None = None
    target_weight_pct: float | None = None
    thesis: str | None = None
    kill_switch: str | None = None
    last_price: float | None = None
    metrics: dict[str, float | None] | None = None
    links: list[EntityLink] | None = None


class TriggerCreateRequest(BaseModel):
    symbol: str
    rule_type: TriggerRuleType
    threshold: float
    strategy_id: str | None = None
    cooldown_minutes: int = 120
    enabled: bool = True
    note: str = ""


class TriggerPatchRequest(BaseModel):
    threshold: float | None = None
    strategy_id: str | None = None
    cooldown_minutes: int | None = Field(default=None, ge=1)
    enabled: bool | None = None
    note: str | None = None


_NON_NULL_TICKER_FIELDS = {"name", "status", "sector", "category", "news_enabled", "default_strategy_id", "thesis", "kill_switch", "metrics", "realized_pnl"}
_NON_NULL_TRIGGER_FIELDS = {"threshold", "cooldown_minutes", "enabled", "note"}


@router.get("/watchlist")
def list_watchlist(request: Request) -> list[dict[str, Any]]:
    rt = _rt(request)
    tickers = rt.store.list_tickers()
    total_val = sum(
        _portfolio_basis_value(
            compute_position_stats(t.cost_basis, t.shares, t.last_price, realized_pnl=t.realized_pnl)
        )
        for t in tickers
        if (t.shares or 0) > 0
    )
    return [_enrich_ticker(rt, t, total_portfolio_value=total_val).model_dump() for t in tickers]


@router.get("/watchlist/categories")
def list_watchlist_categories(request: Request) -> dict[str, Any]:
    return {"categories": _list_categories(_rt(request))}


@router.post("/watchlist/categories")
def create_watchlist_category(body: CategoryCreateRequest, request: Request) -> dict[str, Any]:
    rt = _rt(request)
    name = body.name.strip()
    if not name:
        raise HTTPException(status_code=422, detail="Category name is required")
    _ensure_category_saved(rt, name)
    return {"categories": _list_categories(rt)}


@router.delete("/watchlist/categories/{name}")
def delete_watchlist_category(name: str, request: Request) -> dict[str, Any]:
    rt = _rt(request)
    clean = name.strip()
    saved = rt.store.get_setting(_CATEGORIES_KEY)
    if isinstance(saved, list):
        kept = [str(x).strip() for x in saved if str(x or "").strip() and str(x).strip() != clean]
        rt.store.set_setting(_CATEGORIES_KEY, kept)
    rt.store.clear_ticker_category(clean)
    return {"deleted": True, "categories": _list_categories(rt)}


@router.get("/watchlist/lookup/{symbol}")
async def lookup_ticker_profile(symbol: str, request: Request) -> dict[str, Any]:
    return await _rt(request).sources.lookup_symbol_profile(symbol)


@router.post("/watchlist")
async def add_ticker(body: TickerCreateRequest, request: Request) -> dict[str, Any]:
    rt = _rt(request)
    sym = body.symbol.upper().strip()
    if not sym:
        raise HTTPException(status_code=400, detail="Symbol is required")
    if rt.store.get_ticker(sym):
        raise HTTPException(status_code=409, detail=f"Ticker {sym} already exists")
    name = body.name.strip()
    sector = body.sector.strip()
    if body.auto_fill or not name:
        try:
            profile = await rt.sources.lookup_symbol_profile(sym)
            if not name and profile.get("name"):
                name = str(profile["name"])
            if not sector and profile.get("sector"):
                sector = str(profile["sector"])
        except Exception:
            pass
    category = body.category.strip()
    if category:
        _ensure_category_saved(rt, category)
    profile = TickerProfile(
        symbol=sym,
        name=name or sym,
        status=body.status,
        sector=sector,
        category=category,
        news_enabled=body.news_enabled,
        default_strategy_id=body.default_strategy_id,
        cost_basis=body.cost_basis,
        shares=body.shares,
        realized_pnl=body.realized_pnl,
        target_weight_pct=body.target_weight_pct,
        thesis=body.thesis,
        kill_switch=body.kill_switch,
        last_price=body.last_price,
        prev_close=body.last_price,
        intraday_change_pct=0.0 if body.last_price else None,
        metrics=body.metrics,
    )
    saved = rt.store.upsert_ticker(profile)
    rt.sentinel.restart_quote_stream()
    return _enrich_ticker(rt, saved).model_dump()


@router.get("/watchlist/{symbol}")
def get_ticker(symbol: str, request: Request) -> dict[str, Any]:
    rt = _rt(request)
    profile = rt.store.get_ticker(symbol)
    if not profile:
        raise HTTPException(status_code=404, detail="Ticker not found")
    return _enrich_ticker(rt, profile).model_dump()


@router.patch("/watchlist/{symbol}")
def update_ticker(symbol: str, body: TickerPatchRequest, request: Request) -> dict[str, Any]:
    rt = _rt(request)
    profile = rt.store.get_ticker(symbol)
    if not profile:
        raise HTTPException(status_code=404, detail="Ticker not found")
    patch = body.model_dump(exclude_unset=True)
    null_fields = [k for k in _NON_NULL_TICKER_FIELDS if k in patch and patch[k] is None]
    if null_fields:
        raise HTTPException(
            status_code=422,
            detail=f"Fields cannot be null: {', '.join(sorted(null_fields))}",
        )
    if "shares" in patch:
        sh = patch["shares"]
        if sh is not None and sh < 0:
            raise HTTPException(status_code=422, detail="shares must be >= 0")
        if "status" not in patch:
            patch["status"] = "holding" if (sh is not None and sh > 0) else "watching"
    if "cost_basis" in patch and patch["cost_basis"] is not None and patch["cost_basis"] <= 0:
        raise HTTPException(status_code=422, detail="cost_basis must be > 0")
    links = patch.pop("links", None)
    if "metrics" in patch and isinstance(patch["metrics"], dict):
        merged_metrics = dict(profile.metrics)
        for k, v in patch["metrics"].items():
            if v is None:
                merged_metrics.pop(k, None)
            else:
                if k == "target_fair_value" and float(v) <= 0:
                    raise HTTPException(status_code=422, detail="target_fair_value must be > 0")
                merged_metrics[k] = float(v)
        patch["metrics"] = merged_metrics
    if "category" in patch:
        cat = str(patch["category"]).strip()
        patch["category"] = cat
        if cat:
            _ensure_category_saved(rt, cat)
    updated = profile.model_copy(update=patch)
    saved = rt.store.upsert_ticker(updated)
    if links is not None:
        rt.store.replace_entity_links(
            saved.symbol,
            [EntityLink(**l) if isinstance(l, dict) else l for l in links],
        )
    return _enrich_ticker(rt, saved).model_dump()


@router.delete("/watchlist/{symbol}")
def delete_ticker(symbol: str, request: Request) -> dict[str, Any]:
    rt = _rt(request)
    ok = rt.store.delete_ticker(symbol)
    if not ok:
        raise HTTPException(status_code=404, detail="Ticker not found")
    rt.sentinel.restart_quote_stream()
    return {"deleted": True, "symbol": symbol.upper().strip()}


@router.get("/quotes/stream")
async def stream_quotes_sse(request: Request) -> StreamingResponse:
    """Real-time Server-Sent Events stream pushing live quote ticks and provider status."""
    rt = _rt(request)

    async def _gen():
        q = rt.sentinel.subscribe_quotes()
        try:
            init_payload = json.dumps(rt.sentinel.get_quote_status(), ensure_ascii=False)
            yield f"event: status\ndata: {init_payload}\n\n"
            while True:
                if await request.is_disconnected():
                    break
                try:
                    msg = await asyncio.wait_for(q.get(), timeout=20.0)
                    ev_name = msg.get("event", "quote")
                    data_json = json.dumps(msg.get("data", {}), ensure_ascii=False)
                    yield f"event: {ev_name}\ndata: {data_json}\n\n"
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
        except asyncio.CancelledError:
            pass
        finally:
            rt.sentinel.unsubscribe_quotes(q)

    return StreamingResponse(
        _gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.post("/watchlist/refresh-quotes")
async def refresh_quotes(request: Request) -> dict[str, Any]:
    rt = _rt(request)
    res = await rt.sentinel.refresh_quotes_and_check_triggers()
    if res["triggered"] > 0:
        await rt.sentinel.drain_queue(limit=max(res["triggered"] * 3, 10))
    return res


# ---------------- Price & Valuation Triggers ----------------

@router.get("/triggers")
def list_triggers(request: Request, symbol: str | None = None) -> list[dict[str, Any]]:
    return [t.model_dump() for t in _rt(request).store.list_triggers(symbol)]


@router.post("/triggers")
def create_trigger(body: TriggerCreateRequest, request: Request) -> dict[str, Any]:
    rt = _rt(request)
    sym = body.symbol.upper().strip()
    if not rt.store.get_ticker(sym):
        raise HTTPException(status_code=404, detail=f"Ticker not found: {sym}")
    trg = PriceTrigger(
        trigger_id=f"trg_{uuid.uuid4().hex[:10]}",
        symbol=sym,
        rule_type=body.rule_type,
        threshold=body.threshold,
        strategy_id=body.strategy_id,
        cooldown_minutes=max(1, body.cooldown_minutes),
        enabled=body.enabled,
        note=body.note,
    )
    return rt.store.upsert_trigger(trg).model_dump()


@router.patch("/triggers/{trigger_id}")
def update_trigger(trigger_id: str, body: TriggerPatchRequest, request: Request) -> dict[str, Any]:
    rt = _rt(request)
    existing = rt.store.get_trigger(trigger_id)
    if not existing:
        raise HTTPException(status_code=404, detail="Trigger not found")
    patch = body.model_dump(exclude_unset=True)
    null_fields = [k for k in _NON_NULL_TRIGGER_FIELDS if k in patch and patch[k] is None]
    if null_fields:
        raise HTTPException(
            status_code=422,
            detail=f"Fields cannot be null: {', '.join(sorted(null_fields))}",
        )
    updated = existing.model_copy(update=patch)
    return rt.store.upsert_trigger(updated).model_dump()


@router.delete("/triggers/{trigger_id}")
def delete_trigger(trigger_id: str, request: Request) -> dict[str, Any]:
    ok = _rt(request).store.delete_trigger(trigger_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Trigger not found")
    return {"deleted": True, "trigger_id": trigger_id}

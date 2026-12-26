from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from app.harness.models import ActionEntry, ActionType, ThoughtNote, TickerStatus, utc_now_iso
from app.runtime import AppRuntime

_TRADE_ACTIONS = {"buy", "add", "sell", "trim"}


def recompute_position_from_actions(
    entries: list[ActionEntry],
) -> tuple[float | None, float | None, float, TickerStatus]:
    """Replay trade actions chronologically using Decimal math."""
    trades = [e for e in entries if e.action_type in _TRADE_ACTIONS and e.shares > 0]
    if not trades:
        return None, None, 0.0, "watching"

    cur_shares = Decimal("0")
    avg_cost: Decimal | None = None
    realized = Decimal("0")

    for e in trades:
        sh = Decimal(str(e.shares))
        px = Decimal(str(e.price))
        if e.action_type in {"buy", "add"}:
            new_shares = cur_shares + sh
            if cur_shares > 0 and avg_cost is not None and avg_cost > 0:
                avg_cost = ((cur_shares * avg_cost) + (sh * px)) / new_shares
            else:
                avg_cost = px
            cur_shares = new_shares
        elif e.action_type in {"sell", "trim"}:
            sold = min(cur_shares, sh) if cur_shares > 0 else Decimal("0")
            if sold > 0 and avg_cost is not None and avg_cost > 0:
                realized += (px - avg_cost) * sold
            cur_shares = max(Decimal("0"), cur_shares - sh)
            if cur_shares == 0:
                avg_cost = None

    realized_q = float(realized.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
    if cur_shares > 0:
        shares_out = round(float(cur_shares), 4)
        cost_out = round(float(avg_cost), 4) if avg_cost is not None and avg_cost > 0 else None
        return shares_out, cost_out, realized_q, "holding"
    return 0.0, None, realized_q, "watching"

router = APIRouter(prefix="/api/journal", tags=["journal"])


def _rt(req: Request) -> AppRuntime:
    return req.app.state.runtime


class NoteCreateRequest(BaseModel):
    symbol: str | None = None
    title: str
    content: str
    tags: list[str] = Field(default_factory=list)


class ActionCreateRequest(BaseModel):
    """Manual reflection journal entry only. Does NOT execute any brokerage trade."""

    symbol: str
    action_type: ActionType
    price: float = Field(gt=0, allow_inf_nan=False)
    shares: float = Field(ge=0, allow_inf_nan=False)
    rationale: str = ""
    checklist: list[dict[str, Any]] = Field(default_factory=list)
    executed_at: str | None = None
    sync_holding: bool = True


@router.get("/notes")
def list_notes(request: Request, symbol: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
    return [n.model_dump() for n in _rt(request).store.list_thought_notes(symbol, limit=limit)]


@router.post("/notes")
def create_note(body: NoteCreateRequest, request: Request) -> dict[str, Any]:
    rt = _rt(request)
    note = ThoughtNote(
        note_id=f"note_{uuid.uuid4().hex[:12]}",
        symbol=body.symbol.upper().strip() if body.symbol else None,
        title=body.title.strip() or "随手思考",
        content=body.content.strip(),
        tags=body.tags,
    )
    return rt.store.add_thought_note(note).model_dump()


@router.delete("/notes/{note_id}")
def delete_note(note_id: str, request: Request) -> dict[str, Any]:
    if not _rt(request).store.delete_thought_note(note_id):
        raise HTTPException(status_code=404, detail="Note not found")
    return {"deleted": True}


@router.get("/actions")
def list_actions(request: Request, symbol: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
    return [a.model_dump() for a in _rt(request).store.list_action_entries(symbol, limit=limit)]


@router.post("/actions")
def create_action(body: ActionCreateRequest, request: Request) -> dict[str, Any]:
    if body.action_type != "hold_review" and body.shares <= 0:
        raise HTTPException(status_code=422, detail="shares must be greater than 0 for buy/add/sell/trim actions")
    rt = _rt(request)
    sym = body.symbol.upper().strip()
    profile = rt.store.get_ticker(sym)
    val_snap: dict[str, Any] = {}
    if profile:
        strat = rt.strategies.get(profile.default_strategy_id)
        val = rt.sentinel.context_builder.compute_valuation(sym, strat)
        if val:
            val_snap = {
                "strategy_id": strat.id,
                "fair_value": val.fair_value,
                "margin_of_safety_pct": val.margin_of_safety_pct,
                "zone": val.zone,
            }
    entry = ActionEntry(
        action_id=f"act_{uuid.uuid4().hex[:12]}",
        symbol=sym,
        action_type=body.action_type,
        price=body.price,
        shares=body.shares,
        rationale=body.rationale.strip(),
        checklist=body.checklist,
        valuation_snapshot=val_snap,
        executed_at=body.executed_at or utc_now_iso(),
    )
    if body.sync_holding and profile and body.action_type in {"sell", "trim"}:
        held = float(profile.shares or 0.0)
        if body.shares > held + 1e-9:
            raise HTTPException(
                status_code=422,
                detail=f"Cannot sell {body.shares:g} shares; only {held:g} held",
            )

    existing_trades: list[ActionEntry] = []
    if body.sync_holding and profile and body.action_type in _TRADE_ACTIONS:
        existing_trades = [
            a
            for a in rt.store.list_action_entries_chronological(sym)
            if a.action_type in _TRADE_ACTIONS
        ]
        # Snapshot a pre-existing holding as an opening buy so undoing later trades never erases it.
        if not existing_trades and (profile.shares or 0.0) > 0 and (profile.cost_basis or 0.0) > 0:
            try:
                base_dt = datetime.fromisoformat(entry.executed_at.replace("Z", "+00:00"))
                init_at = (base_dt - timedelta(seconds=1)).replace(microsecond=0).isoformat()
            except Exception:
                init_at = "1970-01-01T00:00:00+00:00"
            rt.store.add_action_entry(
                ActionEntry(
                    action_id=f"act_{uuid.uuid4().hex[:12]}",
                    symbol=sym,
                    action_type="buy",
                    price=float(profile.cost_basis),
                    shares=float(profile.shares),
                    rationale="Initial position",
                    executed_at=init_at,
                )
            )

    saved = rt.store.add_action_entry(entry)

    # Optionally update local ledger ONLY (never places any real order)
    if body.sync_holding and profile and body.action_type in _TRADE_ACTIONS:
        if (
            not existing_trades
            and (profile.shares or 0.0) > 0
            and (profile.cost_basis is None or profile.cost_basis <= 0)
            and body.action_type in {"buy", "add"}
        ):
            profile.status = "holding"
            profile.shares = round(float(profile.shares or 0.0) + body.shares, 4)
            profile.cost_basis = round(body.price, 4)
        else:
            shares_out, cost_out, realized_out, status_out = recompute_position_from_actions(
                rt.store.list_action_entries_chronological(sym)
            )
            profile.shares = shares_out
            profile.cost_basis = cost_out
            profile.realized_pnl = realized_out
            profile.status = status_out
        rt.store.upsert_ticker(profile)

    return saved.model_dump()


@router.delete("/actions/{action_id}")
def delete_action(action_id: str, request: Request) -> dict[str, Any]:
    rt = _rt(request)
    entry = rt.store.get_action_entry(action_id)
    if not entry:
        raise HTTPException(status_code=404, detail="Action entry not found")
    rt.store.delete_action_entry(action_id)
    if entry.action_type in _TRADE_ACTIONS:
        profile = rt.store.get_ticker(entry.symbol)
        if profile:
            shares_out, cost_out, realized_out, status_out = recompute_position_from_actions(
                rt.store.list_action_entries_chronological(entry.symbol)
            )
            profile.shares = shares_out
            profile.cost_basis = cost_out
            profile.realized_pnl = realized_out
            profile.status = status_out
            rt.store.upsert_ticker(profile)
    return {"deleted": True, "action_id": action_id, "symbol": entry.symbol}


@router.get("/search")
def search_history(request: Request, q: str, symbol: str | None = None, limit: int = 12) -> list[dict[str, Any]]:
    return _rt(request).store.search_fts(q, symbol=symbol, limit=limit)


@router.get("/behavior-mirror")
def list_behavior_insights(request: Request) -> list[dict[str, Any]]:
    return [i.model_dump() for i in _rt(request).store.list_behavior_insights()]


@router.post("/behavior-mirror")
def generate_behavior_insights(request: Request) -> list[dict[str, Any]]:
    return [i.model_dump() for i in _rt(request).sentinel.generate_behavior_mirror()]

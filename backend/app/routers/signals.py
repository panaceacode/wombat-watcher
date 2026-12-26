from __future__ import annotations

import hashlib
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from app.runtime import AppRuntime

router = APIRouter(prefix="/api/signals", tags=["signals"])


def _rt(req: Request) -> AppRuntime:
    return req.app.state.runtime


class AnalyzeRequest(BaseModel):
    symbol: str | None = None
    strategy_id: str | None = None
    drain_now: bool = True


@router.get("")
def list_signals(
    request: Request,
    symbol: str | None = None,
    strategy_id: str | None = None,
    min_impact: int = 1,
    limit: int = 80,
) -> list[dict[str, Any]]:
    rt = _rt(request)
    items = rt.store.list_signals(
        symbol=symbol,
        strategy_id=strategy_id,
        min_impact=min_impact,
        limit=limit,
    )
    return [s.model_dump() for s in items]


@router.post("/scan")
async def scan_sources(request: Request, drain_now: bool = True) -> dict[str, Any]:
    rt = _rt(request)
    return await rt.sentinel.scan_sources(drain_immediately=drain_now)


@router.post("/{event_id}/analyze")
async def analyze_event(event_id: str, body: AnalyzeRequest, request: Request) -> dict[str, Any]:
    rt = _rt(request)
    if not rt.providers.is_reasoning_configured():
        raise HTTPException(
            status_code=400,
            detail="Reasoning model is not configured. Go to Plugins & Settings -> Model Router to configure API Key.",
        )
    try:
        job = rt.sentinel.enqueue_manual_analysis(
            event_id,
            symbol=body.symbol,
            strategy_id=body.strategy_id,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    expected_sig_id = f"sig_{hashlib.sha1(job.idempotency_key.encode('utf-8')).hexdigest()[:12]}"
    drained = 0
    if body.drain_now:
        for _ in range(50):
            if rt.store.get_signal(expected_sig_id) is not None:
                break
            ok = await rt.sentinel.process_next_job()
            if not ok:
                break
            drained += 1
    latest = rt.store.get_signal(expected_sig_id) if body.drain_now else None
    return {
        "job": job.model_dump(),
        "drained_jobs": drained,
        "signal": latest.model_dump() if latest else None,
    }


@router.get("/{symbol}/facts")
def list_symbol_facts(symbol: str, request: Request, limit: int = 50) -> list[dict[str, Any]]:
    return [f.model_dump() for f in _rt(request).store.list_analysis_facts(symbol, limit=limit)]

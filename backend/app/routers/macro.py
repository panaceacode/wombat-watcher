from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from app.runtime import AppRuntime

router = APIRouter(prefix="/api/macro", tags=["macro"])


def _rt(req: Request) -> AppRuntime:
    return req.app.state.runtime


class MacroPatchRequest(BaseModel):
    enabled: bool | None = None
    next_release_at: str | None = None
    previous_value: str | None = None
    consensus_value: str | None = None
    actual_value: str | None = None
    notes: str | None = None


_NON_NULL_MACRO_FIELDS = {"enabled", "previous_value", "consensus_value", "actual_value", "notes"}


class MacroTriggerRequest(BaseModel):
    actual_value: str | None = None
    consensus_value: str | None = None
    drain_now: bool = True


@router.get("")
def list_macro(request: Request) -> list[dict[str, Any]]:
    return [m.model_dump() for m in _rt(request).store.list_macro_subscriptions()]


@router.get("/calendar")
def list_macro_calendar(request: Request) -> list[dict[str, Any]]:
    raw = _rt(request).store.get_setting("macro.upcoming_calendar", [])
    return raw if isinstance(raw, list) else []


@router.patch("/{macro_id}")
def update_macro(macro_id: str, body: MacroPatchRequest, request: Request) -> dict[str, Any]:
    rt = _rt(request)
    existing = rt.store.get_macro_subscription(macro_id)
    if not existing:
        raise HTTPException(status_code=404, detail="Macro subscription not found")
    patch = body.model_dump(exclude_unset=True)
    null_fields = [k for k in _NON_NULL_MACRO_FIELDS if k in patch and patch[k] is None]
    if null_fields:
        raise HTTPException(
            status_code=422,
            detail=f"Fields cannot be null: {', '.join(sorted(null_fields))}",
        )
    updated = existing.model_copy(update=patch)
    return rt.store.upsert_macro_subscription(updated).model_dump()


@router.post("/sync")
@router.post("/sync-fred")
async def sync_fred(request: Request) -> dict[str, Any]:
    return await _rt(request).sentinel.sync_fred_macro()


@router.post("/{macro_id}/trigger")
async def trigger_macro(macro_id: str, body: MacroTriggerRequest, request: Request) -> dict[str, Any]:
    rt = _rt(request)
    if not rt.providers.is_reasoning_configured():
        raise HTTPException(
            status_code=400,
            detail="Reasoning model is not configured. Go to Plugins & Settings -> Model Router to configure API Key.",
        )
    existing = rt.store.get_macro_subscription(macro_id)
    if not existing:
        raise HTTPException(status_code=404, detail=f"Macro subscription not found: {macro_id}")
    resolved_actual = (
        (body.actual_value or "").strip()
        or (existing.actual_value or "").strip()
        or (existing.previous_value or "").strip()
        or "Latest official data"
    )
    try:
        job = rt.sentinel.enqueue_macro_trigger(
            macro_id,
            actual_value=resolved_actual,
            consensus_value=body.consensus_value,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    drained = 0
    if body.drain_now:
        drained = await rt.sentinel.drain_queue(limit=10)
    return {"job": job.model_dump(), "drained_jobs": drained}

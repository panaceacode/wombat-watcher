from __future__ import annotations

import json
import logging
import uuid
from collections.abc import AsyncIterator
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from app.harness.models import ThoughtNote
from app.plugins.providers import ProviderNotConfiguredError
from app.runtime import AppRuntime

router = APIRouter(prefix="/api/chat", tags=["chat"])
logger = logging.getLogger(__name__)


def _rt(req: Request) -> AppRuntime:
    return req.app.state.runtime


def _sse_frame(event_name: str, payload: dict[str, Any]) -> str:
    return f"event: {event_name}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


class ChatSendRequest(BaseModel):
    message: str
    strategy_id: str | None = None


class CommitNoteRequest(BaseModel):
    title: str
    content: str


class MCPApprovalRequest(BaseModel):
    approved: bool


@router.get("/{symbol}")
def get_history(symbol: str, request: Request, limit: int = 50) -> list[dict[str, Any]]:
    return [m.model_dump() for m in _rt(request).store.list_chat_messages(symbol, limit=limit)]


@router.delete("/{symbol}")
def clear_history(symbol: str, request: Request) -> dict[str, Any]:
    sym = symbol.upper().strip()
    cleared = _rt(request).sentinel.clear_chat_history(sym)
    return {"cleared": cleared, "symbol": sym}


@router.post("/approvals/{approval_id}")
async def resolve_mcp_approval(approval_id: str, body: MCPApprovalRequest, request: Request) -> dict[str, Any]:
    rt = _rt(request)
    try:
        res = await rt.sentinel.resolve_mcp_approval(approval_id, approved=body.approved)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ProviderNotConfiguredError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {
        "user": res["user"].model_dump() if res.get("user") else None,
        "assistant": res["assistant"].model_dump() if res.get("assistant") else None,
        "pending_approval": res.get("pending_approval"),
        "tool_events": res.get("tool_events") or [],
    }


@router.post("/approvals/{approval_id}/stream")
async def stream_mcp_approval(approval_id: str, body: MCPApprovalRequest, request: Request) -> StreamingResponse:
    rt = _rt(request)
    if approval_id not in rt.sentinel._pending_mcp_approvals:
        raise HTTPException(status_code=404, detail=f"Approval request not found or already resolved: {approval_id}")

    async def _gen() -> AsyncIterator[str]:
        try:
            async for ev in rt.sentinel.stream_resolve_mcp_approval(approval_id, approved=body.approved):
                yield _sse_frame(ev["event"], ev)
        except Exception as exc:
            logger.exception("MCP approval stream failed for %s", approval_id)
            yield _sse_frame("error", {"event": "error", "message": str(exc)})

    return StreamingResponse(
        _gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/{symbol}/stream")
async def stream_message(symbol: str, body: ChatSendRequest, request: Request) -> StreamingResponse:
    rt = _rt(request)
    if not body.message.strip():
        raise HTTPException(status_code=400, detail="Message cannot be empty")
    sym = symbol.upper().strip()
    if not rt.store.get_ticker(sym):
        raise HTTPException(status_code=404, detail=f"Ticker not found: {sym}")
    if not rt.providers.is_reasoning_configured():
        raise HTTPException(
            status_code=400,
            detail="Reasoning model is not configured. Go to Plugins & Settings -> Model Router to set Base URL, Model, and API Key.",
        )

    async def _gen() -> AsyncIterator[str]:
        try:
            async for ev in rt.sentinel.stream_chat_with_ticker(
                sym,
                body.message,
                strategy_id=body.strategy_id,
            ):
                yield _sse_frame(ev["event"], ev)
        except Exception as exc:
            logger.exception("AI chat stream failed for %s", sym)
            yield _sse_frame("error", {"event": "error", "message": str(exc)})

    return StreamingResponse(
        _gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/{symbol}")
async def send_message(symbol: str, body: ChatSendRequest, request: Request) -> dict[str, Any]:
    rt = _rt(request)
    if not body.message.strip():
        raise HTTPException(status_code=400, detail="Message cannot be empty")
    try:
        res = await rt.sentinel.chat_with_ticker_interactive(
            symbol,
            body.message,
            strategy_id=body.strategy_id,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ProviderNotConfiguredError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {
        "user": res["user"].model_dump() if res.get("user") else None,
        "assistant": res["assistant"].model_dump() if res.get("assistant") else None,
        "pending_approval": res.get("pending_approval"),
        "tool_events": res.get("tool_events") or [],
    }


@router.post("/{symbol}/commit-note")
def commit_to_note(symbol: str, body: CommitNoteRequest, request: Request) -> dict[str, Any]:
    rt = _rt(request)
    note = ThoughtNote(
        note_id=f"note_{uuid.uuid4().hex[:12]}",
        symbol=symbol.upper().strip(),
        title=body.title.strip() or f"{symbol.upper()} 辩论结论沉淀",
        content=body.content.strip(),
        tags=["对话沉淀"],
    )
    return rt.store.add_thought_note(note).model_dump()

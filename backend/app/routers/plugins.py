from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from app.harness.financial_math import evaluate_valuation
from app.harness.models import ValuationSpec
from app.runtime import AppRuntime

router = APIRouter(prefix="/api/plugins", tags=["plugins"])


def _rt(req: Request) -> AppRuntime:
    return req.app.state.runtime


class StrategyPayload(BaseModel):
    id: str | None = None
    name: str
    description: str = ""
    triggers: list[str] = Field(
        default_factory=lambda: ["ticker", "industry", "filing", "macro", "price_trigger"]
    )
    push_min_impact: int = Field(default=8, ge=1, le=10)
    lens_md: str = ""
    checklist: list[str] = Field(default_factory=list)
    valuation: ValuationSpec = Field(default_factory=ValuationSpec)


class StrategyUpdatePayload(BaseModel):
    id: str | None = None
    name: str | None = None
    description: str | None = None
    triggers: list[str] | None = None
    push_min_impact: int | None = Field(default=None, ge=1, le=10)
    lens_md: str | None = None
    checklist: list[str] | None = None
    valuation: ValuationSpec | None = None


_NON_NULL_STRATEGY_FIELDS = {"name", "description", "triggers", "push_min_impact", "lens_md", "checklist", "valuation"}


class StrategyCloneRequest(BaseModel):
    new_id: str | None = None
    new_name: str | None = None


class ExternalMountRequest(BaseModel):
    path: str


class ValuationPreviewRequest(BaseModel):
    symbol: str
    valuation: ValuationSpec
    price_override: float | None = None
    strategy_id: str | None = None


class CustomRSSRequest(BaseModel):
    name: str
    url: str
    symbols: list[str] = Field(default_factory=list)


# ---------------- Strategies & Custom Valuation ----------------

@router.get("/strategies")
def list_strategies(request: Request) -> dict[str, Any]:
    rt = _rt(request)
    return {
        "strategies": [p.model_dump() for p in rt.strategies.list()],
        "external_mounts": rt.strategies.get_external_mounts(),
        "hidden_builtins": rt.strategies.get_hidden_builtins(),
    }


@router.post("/strategies")
def create_strategy(body: StrategyPayload, request: Request) -> dict[str, Any]:
    return _rt(request).strategies.create_strategy(body.model_dump()).model_dump()


@router.put("/strategies/{strategy_id}")
def update_strategy(strategy_id: str, body: StrategyUpdatePayload, request: Request) -> dict[str, Any]:
    rt = _rt(request)
    patch = body.model_dump(exclude_unset=True)
    null_fields = [k for k in _NON_NULL_STRATEGY_FIELDS if k in patch and patch[k] is None]
    if null_fields:
        raise HTTPException(
            status_code=422,
            detail=f"Fields cannot be null: {', '.join(sorted(null_fields))}",
        )
    try:
        return rt.strategies.update_strategy(strategy_id, patch).model_dump()
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/strategies/{strategy_id}/clone")
def clone_strategy(strategy_id: str, body: StrategyCloneRequest, request: Request) -> dict[str, Any]:
    try:
        return _rt(request).strategies.clone_strategy(
            strategy_id,
            new_id=body.new_id,
            new_name=body.new_name,
        ).model_dump()
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.delete("/strategies/{strategy_id}")
def delete_strategy(strategy_id: str, request: Request) -> dict[str, Any]:
    try:
        deleted = _rt(request).strategies.delete_strategy(strategy_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not deleted:
        raise HTTPException(status_code=400, detail="Cannot delete read-only external or missing strategy")
    return {"deleted": True, "strategy_id": strategy_id}


@router.post("/strategies/{strategy_id}/reset")
def reset_builtin_strategy(strategy_id: str, request: Request) -> dict[str, Any]:
    try:
        return _rt(request).strategies.reset_builtin_strategy(strategy_id).model_dump()
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/strategies/restore-builtins")
def restore_builtin_strategies(request: Request) -> dict[str, Any]:
    rt = _rt(request)
    restored = rt.strategies.restore_all_builtins()
    return {
        "strategies": [p.model_dump() for p in restored],
        "hidden_builtins": rt.strategies.get_hidden_builtins(),
    }


@router.post("/strategies/external-mounts")
def mount_external_skill(body: ExternalMountRequest, request: Request) -> dict[str, Any]:
    rt = _rt(request)
    try:
        mounted = rt.strategies.add_external_mount(body.path)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {
        "mounted": [p.model_dump() for p in mounted],
        "external_mounts": rt.strategies.get_external_mounts(),
    }


@router.delete("/strategies/external-mounts")
def unmount_external_skill(path: str, request: Request) -> dict[str, Any]:
    mounts = _rt(request).strategies.remove_external_mount(path)
    return {"external_mounts": mounts}


@router.post("/valuation/preview")
def preview_valuation(body: ValuationPreviewRequest, request: Request) -> dict[str, Any]:
    rt = _rt(request)
    profile = rt.store.get_ticker(body.symbol)
    if not profile:
        raise HTTPException(status_code=404, detail=f"Ticker not found: {body.symbol}")
    script_path = None
    if body.strategy_id and body.strategy_id in {p.id for p in rt.strategies.list()}:
        script_path = rt.strategies.get_custom_script_path(body.strategy_id)
    res = evaluate_valuation(
        body.valuation,
        profile.metrics,
        symbol=profile.symbol,
        strategy_id=body.strategy_id or "preview",
        current_price=body.price_override if body.price_override is not None else profile.last_price,
        custom_script_path=script_path,
        ignore_manual_override=True,
    )
    return res.model_dump()


# ---------------- Sources ----------------

@router.get("/sources")
def list_sources(request: Request) -> list[dict[str, Any]]:
    return _rt(request).sources.list_public_configs()


@router.patch("/sources/{source_id}")
def update_source(source_id: str, patch: dict[str, Any], request: Request) -> dict[str, Any]:
    rt = _rt(request)
    try:
        rt.sources.update_config(source_id, patch)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    updated = next((c for c in rt.sources.list_public_configs() if c["source_id"] == source_id), None)
    assert updated is not None
    return updated


@router.post("/sources/custom-rss")
def add_custom_rss(body: CustomRSSRequest, request: Request) -> dict[str, Any]:
    try:
        return _rt(request).sources.add_custom_rss(body.name, body.url, body.symbols).model_dump()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.delete("/sources/{source_id}")
def delete_source(source_id: str, request: Request) -> dict[str, Any]:
    if not _rt(request).sources.delete_source(source_id):
        raise HTTPException(status_code=400, detail="Cannot delete built-in or missing source")
    return {"deleted": True, "source_id": source_id}


# ---------------- Pluggable Quote Providers (Yahoo / IB Gateway / Custom) ----------------

@router.get("/quotes")
def get_quote_providers(request: Request) -> dict[str, Any]:
    rt = _rt(request)
    data = rt.quotes.list_public()
    data["status"] = rt.sentinel.get_quote_status()
    return data


@router.put("/quotes")
def update_quote_providers(payload: dict[str, Any], request: Request) -> dict[str, Any]:
    rt = _rt(request)
    try:
        data = rt.quotes.update_settings(payload)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    rt.sentinel.restart_quote_stream()
    data["status"] = rt.sentinel.get_quote_status()
    return data


@router.post("/quotes/reload")
def reload_quote_providers(request: Request) -> dict[str, Any]:
    rt = _rt(request)
    rt.quotes.reload()
    rt.sentinel.restart_quote_stream()
    data = rt.quotes.list_public()
    data["status"] = rt.sentinel.get_quote_status()
    return data


@router.post("/quotes/test")
async def test_quote_provider(request: Request, provider_id: str | None = None) -> dict[str, Any]:
    rt = _rt(request)
    try:
        if provider_id:
            prov, cfg = rt.quotes.get_provider(provider_id)
        else:
            prov, cfg = rt.quotes.get_active()
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return await prov.test_connection(cfg)


# ---------------- Notifiers & Desktop Alert Queue ----------------

@router.get("/notifiers")
def list_notifiers(request: Request) -> list[dict[str, Any]]:
    return [n.model_dump() for n in _rt(request).notifiers.list_configs()]


@router.patch("/notifiers/{notifier_id}")
def update_notifier(notifier_id: str, patch: dict[str, Any], request: Request) -> dict[str, Any]:
    try:
        return _rt(request).notifiers.update_config(notifier_id, patch).model_dump()
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/notifiers/{notifier_id}/test")
async def test_notifier(notifier_id: str, request: Request) -> dict[str, Any]:
    try:
        return await _rt(request).notifiers.test_notifier(notifier_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/desktop-alerts")
def poll_desktop_alerts(request: Request) -> list[dict[str, Any]]:
    return [a.model_dump() for a in _rt(request).notifiers.drain_desktop_alerts()]


# ---------------- Providers (Dual-Tier Model Router) ----------------

@router.get("/providers")
def get_providers(request: Request) -> dict[str, Any]:
    return _rt(request).providers.get_public_config()


@router.put("/providers")
def update_providers(payload: dict[str, Any], request: Request) -> dict[str, Any]:
    rt = _rt(request)
    try:
        rt.providers.update_config(payload)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return rt.providers.get_public_config()


@router.post("/providers/test")
async def test_provider(request: Request, tier: str = "reasoning_model") -> dict[str, Any]:
    try:
        return await _rt(request).providers.test_connection(tier)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


# ---------------- External MCP Servers (Deferred Search & Call) ----------------

class MCPImportRequest(BaseModel):
    json_text: str


class MCPPresetInstallRequest(BaseModel):
    values: dict[str, Any] = Field(default_factory=dict)
    approval_mode: str | None = None
    auto_sync: bool = True


@router.get("/mcp")
def list_mcp_servers(request: Request) -> dict[str, Any]:
    return {"servers": _rt(request).mcp.list_public_configs()}


@router.get("/mcp/presets")
def list_mcp_presets_route(request: Request) -> dict[str, Any]:
    from app.plugins.mcp_presets import list_mcp_presets

    rt = _rt(request)
    installed_ids = {c.server_id for c in rt.mcp.list_configs()}
    return {"presets": list_mcp_presets(installed_ids=installed_ids)}


@router.post("/mcp/presets/{preset_id}/install")
async def install_mcp_preset(preset_id: str, body: MCPPresetInstallRequest, request: Request) -> dict[str, Any]:
    from app.plugins.mcp_presets import compile_preset_to_payload

    rt = _rt(request)
    existing_dict: dict[str, Any] | None = None
    try:
        existing_dict = rt.mcp.get_config(preset_id).model_dump()
    except KeyError:
        pass
    try:
        payload = compile_preset_to_payload(
            preset_id,
            body.values,
            approval_mode=body.approval_mode,
            existing_config=existing_dict,
        )
        saved = rt.mcp.upsert_config(payload)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    sync_res: dict[str, Any] | None = None
    if body.auto_sync:
        sync_res = await rt.mcp.test_and_refresh_server(saved.server_id)
    pub = next((s for s in rt.mcp.list_public_configs() if s["server_id"] == saved.server_id), None)
    assert pub is not None
    return {"server": pub, "sync": sync_res}


@router.post("/mcp")
def upsert_mcp_server(payload: dict[str, Any], request: Request) -> dict[str, Any]:
    rt = _rt(request)
    try:
        saved = rt.mcp.upsert_config(payload)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    pub = next((s for s in rt.mcp.list_public_configs() if s["server_id"] == saved.server_id), None)
    assert pub is not None
    return pub


@router.post("/mcp/import")
def import_mcp_servers(body: MCPImportRequest, request: Request) -> dict[str, Any]:
    rt = _rt(request)
    try:
        saved = rt.mcp.import_json(body.json_text)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {
        "imported": [s.server_id for s in saved],
        "servers": rt.mcp.list_public_configs(),
    }


@router.patch("/mcp/{server_id}")
def update_mcp_server(server_id: str, patch: dict[str, Any], request: Request) -> dict[str, Any]:
    rt = _rt(request)
    try:
        updated = rt.mcp.update_config(server_id, patch)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    pub = next((s for s in rt.mcp.list_public_configs() if s["server_id"] == updated.server_id), None)
    assert pub is not None
    return pub


@router.delete("/mcp/{server_id}")
def delete_mcp_server(server_id: str, request: Request) -> dict[str, Any]:
    if not _rt(request).mcp.delete_config(server_id):
        raise HTTPException(status_code=404, detail=f"MCP Server not found: {server_id}")
    return {"deleted": True, "server_id": server_id}


@router.post("/mcp/{server_id}/test")
async def test_mcp_server(server_id: str, request: Request) -> dict[str, Any]:
    try:
        return await _rt(request).mcp.test_and_refresh_server(server_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


# ---------------- Langfuse Observability (Optional) ----------------

@router.get("/langfuse")
def get_langfuse_config(request: Request) -> dict[str, Any]:
    return _rt(request).langfuse.get_public_config()


@router.put("/langfuse")
def update_langfuse_config(payload: dict[str, Any], request: Request) -> dict[str, Any]:
    try:
        return _rt(request).langfuse.update_config(payload)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/langfuse/test")
def test_langfuse_config(request: Request, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    try:
        return _rt(request).langfuse.auth_check(payload)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


class LocaleUpdateRequest(BaseModel):
    locale: str


@router.put("/locale")
def set_ui_locale(body: LocaleUpdateRequest, request: Request) -> dict[str, str]:
    loc = "zh" if (body.locale or "").strip().lower().startswith("zh") else "en"
    _rt(request).store.set_setting("ui.locale", loc)
    return {"locale": loc}


# ---------------- Queue & Trajectory Audit ----------------

@router.get("/queue")
def list_queue(request: Request, status: str | None = None, limit: int = 80) -> dict[str, Any]:
    rt = _rt(request)
    return {
        "stats": rt.store.queue_stats(),
        "items": [q.model_dump() for q in rt.store.list_queue_items(status=status, limit=limit)],
    }


@router.post("/queue/drain")
async def drain_queue(request: Request, limit: int = 20) -> dict[str, Any]:
    rt = _rt(request)
    processed = await rt.sentinel.drain_queue(limit=limit)
    return {"processed": processed, "stats": rt.store.queue_stats()}


@router.get("/trajectory")
def list_trajectory(request: Request, symbol: str | None = None, limit: int = 80) -> list[dict[str, Any]]:
    return [t.model_dump() for t in _rt(request).store.list_trajectory(limit=limit, symbol=symbol)]

from __future__ import annotations

import asyncio
import json
import os
import re
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator, Literal

from pydantic import BaseModel, Field

from app.plugins import validate_http_url
from app.storage.base import Storage

MCP_SERVERS_KEY = "plugins.mcp_servers"
MCP_TOOL_CACHE_KEY = "plugins.mcp_tool_cache"

_SERVER_ID_RE = re.compile(r"[^a-z0-9_-]+")
_TOKEN_RE = re.compile(r"[a-z0-9_]+|[\u4e00-\u9fff]{2,}")
_MAX_TOOL_OUTPUT_CHARS = 12000


def normalize_server_id(raw: str) -> str:
    slug = _SERVER_ID_RE.sub("_", (raw or "").strip().lower()).strip("_-")
    return slug[:48] or "mcp_server"


def normalize_transport(raw: str) -> Literal["stdio", "http", "sse"]:
    val = (raw or "stdio").strip().lower().replace("-", "_")
    if val in ("streamable_http", "http", "streamablehttp"):
        return "http"
    if val == "sse":
        return "sse"
    return "stdio"


def _mask_secret(value: str) -> str:
    if not value:
        return ""
    if len(value) <= 6:
        return "***"
    return f"{value[:3]}...{value[-3:]}"


def _is_masked(value: str) -> bool:
    return value == "***" or "..." in value


def _tokenize(text: str) -> set[str]:
    lowered = (text or "").lower()
    tokens = set(_TOKEN_RE.findall(lowered))
    # Also include individual CJK bigrams for substring matches
    for m in re.findall(r"[\u4e00-\u9fff]{2,}", lowered):
        for i in range(len(m) - 1):
            tokens.add(m[i : i + 2])
    return tokens


class MCPServerConfig(BaseModel):
    server_id: str
    name: str
    transport: Literal["stdio", "http", "sse"] = "stdio"
    command: str = ""
    args: list[str] = Field(default_factory=list)
    url: str = ""
    env: dict[str, str] = Field(default_factory=dict)
    headers: dict[str, str] = Field(default_factory=dict)
    enabled: bool = True
    approval_mode: Literal["auto", "confirm"] = "confirm"
    description: str = ""

    def validate_spec(self) -> None:
        if self.transport == "stdio":
            if not self.command.strip():
                raise ValueError(f"MCP Server '{self.server_id}' (stdio) requires a command (e.g. npx / uvx / python)")
        else:
            if not self.url.strip():
                raise ValueError(f"MCP Server '{self.server_id}' ({self.transport}) requires an http:// or https:// URL")
            validate_http_url(self.url.strip(), allow_private=True)


class MCPToolInfo(BaseModel):
    server_id: str
    name: str
    description: str = ""
    input_schema: dict[str, Any] = Field(default_factory=dict)

    @property
    def full_name(self) -> str:
        return f"{self.server_id}.{self.name}"


def _coerce_server_config(data: dict[str, Any]) -> MCPServerConfig:
    raw_id = str(data.get("server_id") or data.get("name") or "mcp_server")
    sid = normalize_server_id(raw_id)
    name = str(data.get("name") or sid).strip() or sid
    raw_transport = data.get("transport") or data.get("type")
    if not raw_transport:
        raw_transport = "http" if str(data.get("url") or "").strip() else "stdio"
    transport = normalize_transport(str(raw_transport))

    raw_args = data.get("args", [])
    if isinstance(raw_args, str):
        args_list = [a for a in raw_args.split() if a]
    elif isinstance(raw_args, (list, tuple)):
        args_list = [str(a) for a in raw_args if str(a).strip()]
    else:
        args_list = []

    raw_env = data.get("env")
    env_dict = (
        {str(k).strip(): str(v) for k, v in raw_env.items() if str(k).strip()}
        if isinstance(raw_env, dict)
        else {}
    )

    raw_headers = data.get("headers")
    headers_dict = (
        {str(k).strip(): str(v) for k, v in raw_headers.items() if str(k).strip()}
        if isinstance(raw_headers, dict)
        else {}
    )

    raw_approval = str(data.get("approval_mode") or "confirm").strip().lower()
    approval_mode: Literal["auto", "confirm"] = "auto" if raw_approval == "auto" else "confirm"

    cfg = MCPServerConfig(
        server_id=sid,
        name=name,
        transport=transport,
        command=str(data.get("command") or "").strip(),
        args=args_list,
        url=str(data.get("url") or "").strip(),
        env=env_dict,
        headers=headers_dict,
        enabled=bool(data.get("enabled", True)),
        approval_mode=approval_mode,
        description=str(data.get("description") or "").strip(),
    )
    cfg.validate_spec()
    return cfg


def parse_mcp_servers_json(raw_text: str) -> list[MCPServerConfig]:
    """Parse standard Claude Desktop / Cursor `{\"mcpServers\": {...}}` or single-server JSON."""
    try:
        parsed = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid JSON: {exc}") from exc
    if not isinstance(parsed, dict):
        raise ValueError("JSON root must be an object")

    if isinstance(parsed.get("mcpServers"), dict):
        mapping = parsed["mcpServers"]
    elif "command" in parsed or "url" in parsed:
        sid = str(parsed.get("server_id") or parsed.get("name") or "custom_mcp")
        mapping = {sid: parsed}
    else:
        mapping = parsed

    out: list[MCPServerConfig] = []
    for raw_key, item in mapping.items():
        if not isinstance(item, dict):
            continue
        merged = dict(item)
        merged.setdefault("server_id", str(raw_key))
        merged.setdefault("name", str(raw_key))
        out.append(_coerce_server_config(merged))
    if not out:
        raise ValueError("No valid MCP server definitions found (each entry needs 'command' or 'url')")
    return out


def _extract_tool_schema(tool: Any) -> dict[str, Any]:
    raw = getattr(tool, "input_schema", None)
    if raw is None:
        raw = getattr(tool, "inputSchema", None)
    if isinstance(raw, dict):
        return raw
    if hasattr(raw, "model_dump"):
        return dict(raw.model_dump())
    return {"type": "object", "properties": {}}


def _extract_call_result_text(result: Any) -> str:
    structured = getattr(result, "structured_content", None)
    if structured is not None:
        if isinstance(structured, (dict, list)):
            text = json.dumps(structured, ensure_ascii=False, indent=2)
        else:
            text = str(structured)
    else:
        blocks = getattr(result, "content", None) or []
        parts: list[str] = []
        for blk in blocks:
            txt = getattr(blk, "text", None)
            if txt is not None:
                parts.append(str(txt))
            elif hasattr(blk, "model_dump"):
                parts.append(json.dumps(blk.model_dump(), ensure_ascii=False))
            else:
                parts.append(str(blk))
        text = "\n".join(parts).strip()

    if len(text) > _MAX_TOOL_OUTPUT_CHARS:
        return text[:_MAX_TOOL_OUTPUT_CHARS] + "\n...[truncated]"
    return text or "(empty tool output)"


class MCPRegistry:
    """Manages external MCP servers with deferred 2-facade-tool search & call discovery."""

    def __init__(self, store: Storage) -> None:
        self._store = store

    # ---------------- Storage & CRUD ----------------

    def list_configs(self) -> list[MCPServerConfig]:
        raw = self._store.get_setting(MCP_SERVERS_KEY, [])
        if not isinstance(raw, list):
            return []
        out: list[MCPServerConfig] = []
        for item in raw:
            if not isinstance(item, dict):
                continue
            try:
                out.append(MCPServerConfig(**item))
            except Exception:
                continue
        return out

    def _save_configs(self, configs: list[MCPServerConfig]) -> None:
        self._store.set_setting(MCP_SERVERS_KEY, [c.model_dump() for c in configs])

    def _load_tool_cache(self) -> dict[str, list[MCPToolInfo]]:
        raw = self._store.get_setting(MCP_TOOL_CACHE_KEY, {})
        if not isinstance(raw, dict):
            return {}
        cache: dict[str, list[MCPToolInfo]] = {}
        for sid, tools_raw in raw.items():
            if not isinstance(tools_raw, list):
                continue
            items: list[MCPToolInfo] = []
            for t in tools_raw:
                if not isinstance(t, dict):
                    continue
                try:
                    items.append(MCPToolInfo(**t))
                except Exception:
                    continue
            cache[str(sid)] = items
        return cache

    def _save_tool_cache(self, cache: dict[str, list[MCPToolInfo]]) -> None:
        payload = {sid: [t.model_dump() for t in items] for sid, items in cache.items()}
        self._store.set_setting(MCP_TOOL_CACHE_KEY, payload)

    def get_config(self, server_id: str) -> MCPServerConfig:
        sid = normalize_server_id(server_id)
        for cfg in self.list_configs():
            if cfg.server_id == sid:
                return cfg
        raise KeyError(f"MCP Server not found: {server_id}")

    def list_public_configs(self) -> list[dict[str, Any]]:
        cache = self._load_tool_cache()
        out: list[dict[str, Any]] = []
        for cfg in self.list_configs():
            d = cfg.model_dump()
            d["env"] = {k: _mask_secret(v) for k, v in cfg.env.items()}
            d["headers"] = {k: _mask_secret(v) for k, v in cfg.headers.items()}
            tools = cache.get(cfg.server_id, [])
            d["tool_count"] = len(tools)
            d["tools"] = [
                {
                    "server_id": t.server_id,
                    "name": t.name,
                    "full_name": t.full_name,
                    "description": t.description,
                    "input_schema": t.input_schema,
                }
                for t in tools
            ]
            out.append(d)
        return out

    def _merge_secrets(self, existing: dict[str, str], incoming: dict[str, str]) -> dict[str, str]:
        merged: dict[str, str] = {}
        for k, v in incoming.items():
            key = str(k).strip()
            if not key:
                continue
            val = str(v)
            if _is_masked(val) and key in existing:
                merged[key] = existing[key]
            else:
                merged[key] = val
        return merged

    def upsert_config(self, payload: dict[str, Any]) -> MCPServerConfig:
        configs = self.list_configs()
        raw_id = str(payload.get("server_id") or payload.get("name") or "mcp_server")
        sid = normalize_server_id(raw_id)
        existing_idx = next((i for i, c in enumerate(configs) if c.server_id == sid), None)
        merged_payload = dict(payload)
        merged_payload["server_id"] = sid
        if existing_idx is not None:
            prev = configs[existing_idx]
            if isinstance(payload.get("env"), dict):
                merged_payload["env"] = self._merge_secrets(prev.env, payload["env"])
            if isinstance(payload.get("headers"), dict):
                merged_payload["headers"] = self._merge_secrets(prev.headers, payload["headers"])
        cfg = _coerce_server_config(merged_payload)
        if existing_idx is not None:
            configs[existing_idx] = cfg
        else:
            configs.append(cfg)
        self._save_configs(configs)
        return cfg

    def update_config(self, server_id: str, patch: dict[str, Any]) -> MCPServerConfig:
        configs = self.list_configs()
        sid = normalize_server_id(server_id)
        for i, prev in enumerate(configs):
            if prev.server_id != sid:
                continue
            data = prev.model_dump()
            for k, v in patch.items():
                if k == "server_id":
                    continue
                if k == "env" and isinstance(v, dict):
                    data["env"] = self._merge_secrets(prev.env, v)
                elif k == "headers" and isinstance(v, dict):
                    data["headers"] = self._merge_secrets(prev.headers, v)
                else:
                    data[k] = v
            updated = _coerce_server_config(data)
            configs[i] = updated
            self._save_configs(configs)
            return updated
        raise KeyError(f"MCP Server not found: {server_id}")

    def delete_config(self, server_id: str) -> bool:
        sid = normalize_server_id(server_id)
        configs = self.list_configs()
        kept = [c for c in configs if c.server_id != sid]
        if len(kept) == len(configs):
            return False
        self._save_configs(kept)
        cache = self._load_tool_cache()
        if sid in cache:
            cache.pop(sid, None)
            self._save_tool_cache(cache)
        return True

    def import_json(self, raw_text: str) -> list[MCPServerConfig]:
        parsed = parse_mcp_servers_json(raw_text)
        saved: list[MCPServerConfig] = []
        for cfg in parsed:
            saved.append(self.upsert_config(cfg.model_dump()))
        return saved

    # ---------------- Deferred Tool Search Gateway (2 Facade Tools) ----------------

    def list_enabled_tools(self) -> list[MCPToolInfo]:
        cache = self._load_tool_cache()
        out: list[MCPToolInfo] = []
        for cfg in self.list_configs():
            if not cfg.enabled:
                continue
            out.extend(cache.get(cfg.server_id, []))
        return out

    def has_enabled_tools(self) -> bool:
        return len(self.list_enabled_tools()) > 0

    def connected_servers_directory(self) -> str:
        """Stable sorted 1-line summary per enabled MCP server with cached tools."""
        cache = self._load_tool_cache()
        lines: list[str] = []
        for cfg in sorted(self.list_configs(), key=lambda c: c.server_id):
            if not cfg.enabled:
                continue
            tools = cache.get(cfg.server_id, [])
            if not tools:
                continue
            desc = (cfg.description or cfg.transport).replace("\n", " ").strip()[:120]
            noun = "tool" if len(tools) == 1 else "tools"
            lines.append(f"- {cfg.server_id} ({len(tools)} {noun}, approval: {cfg.approval_mode}): {desc}")
        return "\n".join(lines)

    def exposed_facade_tools(self) -> list[dict[str, Any]]:
        """Always expose only 2 facade tools to avoid prompt bloat across many MCP servers."""
        return [
            {
                "type": "function",
                "function": {
                    "name": "mcp_tool_search",
                    "description": (
                        "Search connected external MCP server tools by keyword or natural language task. "
                        "Returns Top-K matching tools with their exact JSON parameter schemas and approval mode."
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "query": {
                                "type": "string",
                                "description": "Natural language task or keywords describing the needed tool",
                            },
                            "server_id": {
                                "type": "string",
                                "description": "Optional MCP server_id filter",
                            },
                            "limit": {
                                "type": "integer",
                                "minimum": 1,
                                "maximum": 10,
                            },
                        },
                        "required": ["query"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "mcp_call_tool",
                    "description": (
                        "Execute a discovered external MCP tool using its full name (<server_id>.<tool_name>) "
                        "and JSON arguments matching the schema returned by mcp_tool_search."
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "tool_name": {
                                "type": "string",
                                "description": "Full MCP tool name (<server_id>.<tool_name>)",
                            },
                            "arguments": {
                                "type": "object",
                                "description": "JSON arguments matching the tool's input_schema",
                            },
                        },
                        "required": ["tool_name", "arguments"],
                    },
                },
            },
        ]

    def tool_search(
        self,
        query: str,
        *,
        server_id: str | None = None,
        limit: int = 5,
    ) -> list[dict[str, Any]]:
        """Rank enabled cached MCP tools by bilingual token overlap and exact name/server matches."""
        cap = max(1, min(10, int(limit or 5)))
        enabled_cfgs = {c.server_id: c for c in self.list_configs() if c.enabled}
        cache = self._load_tool_cache()
        filter_sid = normalize_server_id(server_id) if server_id and server_id.strip() else None

        q_lower = (query or "").strip().lower()
        q_tokens = _tokenize(query)

        scored: list[tuple[float, MCPToolInfo, MCPServerConfig]] = []
        for sid, cfg in enabled_cfgs.items():
            if filter_sid and sid != filter_sid:
                continue
            for tool in cache.get(sid, []):
                full = tool.full_name.lower()
                props = " ".join(str(k) for k in (tool.input_schema.get("properties") or {}).keys())
                blob = f"{full} {tool.description} {cfg.description} {props}".lower()
                b_tokens = _tokenize(blob)

                score = 0.0
                if q_lower:
                    if q_lower == tool.name.lower() or q_lower == full:
                        score += 10.0
                    elif q_lower in full:
                        score += 5.0
                    elif q_lower in blob:
                        score += 2.5
                if q_tokens:
                    overlap = q_tokens & b_tokens
                    score += len(overlap) * 1.5
                    # Bonus when query token hits the tool name directly
                    name_tokens = _tokenize(f"{tool.server_id} {tool.name}")
                    score += len(q_tokens & name_tokens) * 2.0
                # Keep non-matching tools with tiny baseline when query is very broad
                scored.append((score, tool, cfg))

        scored.sort(key=lambda item: (-item[0], item[1].full_name))
        # Prefer positive matches if any exist; otherwise return Top-K directory items
        pos = [item for item in scored if item[0] > 0]
        selected = (pos if pos else scored)[:cap]

        return [
            {
                "tool_name": tool.full_name,
                "server_id": tool.server_id,
                "name": tool.name,
                "description": tool.description,
                "approval_mode": cfg.approval_mode,
                "input_schema": tool.input_schema,
            }
            for _, tool, cfg in selected
        ]

    def resolve_tool(self, full_name: str) -> tuple[MCPServerConfig, MCPToolInfo]:
        raw = (full_name or "").strip()
        if "." not in raw:
            raise KeyError(f"Invalid MCP tool name '{raw}'; expected '<server_id>.<tool_name>'")
        sid_raw, tname = raw.split(".", 1)
        sid = normalize_server_id(sid_raw)
        cfg = self.get_config(sid)
        if not cfg.enabled:
            raise PermissionError(f"MCP Server '{sid}' is disabled")
        cache = self._load_tool_cache()
        for tool in cache.get(sid, []):
            if tool.name == tname:
                return cfg, tool
        raise KeyError(f"Tool '{tname}' not found on MCP Server '{sid}'. Refresh server tools first.")

    def get_approval_mode(self, full_name: str) -> Literal["auto", "confirm"]:
        try:
            cfg, _ = self.resolve_tool(full_name)
            return cfg.approval_mode
        except Exception:
            return "confirm"

    # ---------------- Live MCP Transport (mcp 2.x SDK) ----------------

    @asynccontextmanager
    async def _open_session(self, cfg: MCPServerConfig) -> AsyncIterator[Any]:
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.sse import sse_client
        from mcp.client.stdio import stdio_client
        from mcp.client.streamable_http import streamable_http_client
        from mcp.shared._httpx_utils import create_mcp_http_client

        if cfg.transport == "stdio":
            merged_env = dict(os.environ)
            merged_env.update(cfg.env)
            params = StdioServerParameters(command=cfg.command, args=cfg.args, env=merged_env)
            async with stdio_client(params) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    yield session
        elif cfg.transport == "http":
            validate_http_url(cfg.url, allow_private=True)
            async with create_mcp_http_client(headers=cfg.headers or None) as http_client:
                async with streamable_http_client(cfg.url, http_client=http_client) as streams:
                    read, write = streams[0], streams[1]
                    async with ClientSession(read, write) as session:
                        await session.initialize()
                        yield session
        else:
            validate_http_url(cfg.url, allow_private=True)
            async with sse_client(cfg.url, headers=cfg.headers or None) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    yield session

    async def test_and_refresh_server(self, server_id: str) -> dict[str, Any]:
        cfg = self.get_config(server_id)
        try:
            async def _run() -> list[MCPToolInfo]:
                async with self._open_session(cfg) as session:
                    resp = await session.list_tools()
                    raw_tools = getattr(resp, "tools", None) or []
                    return [
                        MCPToolInfo(
                            server_id=cfg.server_id,
                            name=str(getattr(t, "name", "")),
                            description=str(getattr(t, "description", "") or ""),
                            input_schema=_extract_tool_schema(t),
                        )
                        for t in raw_tools
                        if getattr(t, "name", None)
                    ]

            tools = await asyncio.wait_for(_run(), timeout=15.0)
            cache = self._load_tool_cache()
            cache[cfg.server_id] = tools
            self._save_tool_cache(cache)
            return {
                "ok": True,
                "server_id": cfg.server_id,
                "tool_count": len(tools),
                "tools": [
                    {
                        "server_id": t.server_id,
                        "name": t.name,
                        "full_name": t.full_name,
                        "description": t.description,
                        "input_schema": t.input_schema,
                    }
                    for t in tools
                ],
                "message": f"Connected: discovered {len(tools)} tool(s)",
            }
        except Exception as exc:
            return {
                "ok": False,
                "server_id": cfg.server_id,
                "tool_count": 0,
                "tools": [],
                "message": f"Connection failed: {exc}",
            }

    async def call_tool(self, full_name: str, arguments: dict[str, Any] | None = None) -> str:
        cfg, tool = self.resolve_tool(full_name)
        args = arguments if isinstance(arguments, dict) else {}

        async def _run() -> str:
            async with self._open_session(cfg) as session:
                result = await session.call_tool(tool.name, arguments=args)
                return _extract_call_result_text(result)

        return await asyncio.wait_for(_run(), timeout=30.0)

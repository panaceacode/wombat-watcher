from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.config import load_settings
from app.main import create_app
from app.plugins.mcp_client import MCPRegistry, MCPToolInfo, parse_mcp_servers_json
from app.storage.sqlite_store import SQLiteStore


def test_parse_mcp_servers_json_variants() -> None:
    claude_json = json.dumps(
        {
            "mcpServers": {
                "docs-fs": {
                    "command": "npx",
                    "args": ["-y", "@modelcontextprotocol/server-filesystem", "/tmp"],
                    "description": "Local docs",
                },
                "broker-api": {
                    "url": "http://127.0.0.1:9000/mcp",
                    "transport": "streamable_http",
                    "approval_mode": "confirm",
                    "headers": {"Authorization": "Bearer secret-123456"},
                },
            }
        }
    )
    parsed = parse_mcp_servers_json(claude_json)
    assert len(parsed) == 2
    by_id = {c.server_id: c for c in parsed}
    assert by_id["docs-fs"].transport == "stdio"
    assert by_id["docs-fs"].args == ["-y", "@modelcontextprotocol/server-filesystem", "/tmp"]
    assert by_id["broker-api"].transport == "http"
    assert by_id["broker-api"].approval_mode == "confirm"

    single = parse_mcp_servers_json(json.dumps({"name": "Notion", "url": "https://mcp.example.com/sse", "type": "sse"}))
    assert len(single) == 1
    assert single[0].transport == "sse"

    with pytest.raises(ValueError):
        parse_mcp_servers_json("not-json")

    with pytest.raises(ValueError):
        parse_mcp_servers_json(json.dumps({"mcpServers": {"bad": {}}}))


def test_mcp_registry_crud_masking_and_deferred_search(tmp_path: Path) -> None:
    store = SQLiteStore(tmp_path / "mcp.db")
    try:
        reg = MCPRegistry(store)
        saved = reg.upsert_config(
            {
                "name": "Notion Docs",
                "transport": "http",
                "url": "https://mcp.example.com/mcp",
                "headers": {"Authorization": "Bearer my-super-secret-token"},
                "approval_mode": "confirm",
                "description": "Read and write research documents",
            }
        )
        assert saved.server_id == "notion_docs"

        pub = reg.list_public_configs()
        assert len(pub) == 1
        assert pub[0]["headers"]["Authorization"] != "Bearer my-super-secret-token"
        assert "..." in pub[0]["headers"]["Authorization"]

        # Updating with masked secret preserves the real value
        reg.update_config(
            saved.server_id,
            {"description": "Updated docs", "headers": {"Authorization": pub[0]["headers"]["Authorization"]}},
        )
        assert reg.get_config(saved.server_id).headers["Authorization"] == "Bearer my-super-secret-token"
        assert reg.get_config(saved.server_id).description == "Updated docs"

        # Seed cached tools and verify 2-facade-tool deferred gateway
        reg._save_tool_cache(
            {
                saved.server_id: [
                    MCPToolInfo(
                        server_id=saved.server_id,
                        name="create_report",
                        description="Create a Markdown research report page",
                        input_schema={"type": "object", "properties": {"title": {"type": "string"}, "body": {"type": "string"}}},
                    ),
                    MCPToolInfo(
                        server_id=saved.server_id,
                        name="list_positions",
                        description="Fetch read-only account summary",
                        input_schema={"type": "object", "properties": {}},
                    ),
                ]
            }
        )
        assert reg.has_enabled_tools() is True
        facade = reg.exposed_facade_tools()
        assert [t["function"]["name"] for t in facade] == ["mcp_tool_search", "mcp_call_tool"]
        directory = reg.connected_servers_directory()
        assert "notion_docs (2 tools, approval: confirm)" in directory

        hits = reg.tool_search("research report markdown")
        assert len(hits) >= 1
        assert hits[0]["tool_name"] == "notion_docs.create_report"
        assert hits[0]["approval_mode"] == "confirm"
        assert "title" in hits[0]["input_schema"]["properties"]

        assert reg.delete_config(saved.server_id) is True
        assert reg.list_configs() == []
        assert reg.has_enabled_tools() is False
    finally:
        store.close()


def test_mcp_chat_deferred_search_and_approval_flow(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    settings = load_settings(db_path=tmp_path / "chat_mcp.db", worker_enabled=False)
    app = create_app(settings)
    with TestClient(app) as client:
        rt = app.state.runtime
        rt.providers.update_config(
            {
                "reasoning_model": {
                    "provider_type": "openai_compat",
                    "base_url": "http://127.0.0.1:11434/v1",
                    "api_key": "",
                    "model": "test-model",
                }
            }
        )
        rt.mcp.upsert_config(
            {
                "server_id": "docs",
                "name": "Docs MCP",
                "transport": "stdio",
                "command": "echo",
                "approval_mode": "confirm",
                "description": "Write research docs",
            }
        )
        rt.mcp._save_tool_cache(
            {
                "docs": [
                    MCPToolInfo(
                        server_id="docs",
                        name="write_doc",
                        description="Write a research note markdown file",
                        input_schema={"type": "object", "properties": {"title": {"type": "string"}}},
                    )
                ]
            }
        )

        # Confirm HTTP CRUD endpoints work
        lst = client.get("/api/plugins/mcp")
        assert lst.status_code == 200
        assert lst.json()["servers"][0]["tool_count"] == 1

        executed_calls: list[tuple[str, dict[str, Any]]] = []

        async def fake_call_tool(full_name: str, arguments: dict[str, Any] | None = None) -> str:
            executed_calls.append((full_name, arguments or {}))
            return json.dumps({"ok": True, "path": "/tmp/nvda.md"})

        monkeypatch.setattr(rt.mcp, "call_tool", fake_call_tool)

        # Simulate: round 1 -> mcp_tool_search, round 2 -> mcp_call_tool (confirm), round 3 -> final reply
        responses = [
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "id": "tc_search",
                        "type": "function",
                        "function": {"name": "mcp_tool_search", "arguments": json.dumps({"query": "write research note"})},
                    }
                ],
            },
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "id": "tc_call",
                        "type": "function",
                        "function": {
                            "name": "mcp_call_tool",
                            "arguments": json.dumps({"tool_name": "docs.write_doc", "arguments": {"title": "NVDA Memo"}}),
                        },
                    }
                ],
            },
            {"role": "assistant", "content": "Done! Saved NVDA Memo to /tmp/nvda.md."},
        ]

        async def fake_call_chat_messages(tier: Any, messages: list[dict[str, Any]], *, tools: Any = None, temperature: float = 0.2) -> dict[str, Any]:
            if tools is not None:
                names = {t["function"]["name"] for t in tools}
                assert "mcp_tool_search" in names
                assert "mcp_call_tool" in names
                assert "docs.write_doc" not in names
            return responses.pop(0)

        monkeypatch.setattr(rt.providers, "_call_chat_messages", fake_call_chat_messages)

        # 1) Send chat -> pauses for manual approval on docs.write_doc
        r1 = client.post("/api/chat/NVDA", json={"message": "Save a research memo for NVDA"})
        assert r1.status_code == 200
        d1 = r1.json()
        assert d1["assistant"] is None
        assert d1["pending_approval"] is not None
        assert d1["pending_approval"]["tool_name"] == "docs.write_doc"
        assert executed_calls == []
        approval_id = d1["pending_approval"]["approval_id"]

        # 2) Approve -> executes tool and returns final assistant message
        r2 = client.post(f"/api/chat/approvals/{approval_id}", json={"approved": True})
        assert r2.status_code == 200
        d2 = r2.json()
        assert d2["pending_approval"] is None
        assert d2["assistant"]["content"] == "Done! Saved NVDA Memo to /tmp/nvda.md."
        assert executed_calls == [("docs.write_doc", {"title": "NVDA Memo"})]

        # 3) Reject path -> does NOT execute tool
        executed_calls.clear()
        responses.extend(
            [
                {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "id": "tc_call_2",
                            "type": "function",
                            "function": {
                                "name": "mcp_call_tool",
                                "arguments": json.dumps({"tool_name": "docs.write_doc", "arguments": {"title": "Skip"}}),
                            },
                        }
                    ],
                },
                {"role": "assistant", "content": "Understood, I did not write the file."},
            ]
        )
        r3 = client.post("/api/chat/NVDA", json={"message": "Write another memo"})
        apr2 = r3.json()["pending_approval"]["approval_id"]
        r4 = client.post(f"/api/chat/approvals/{apr2}", json={"approved": False})
        assert r4.status_code == 200
        assert r4.json()["assistant"]["content"] == "Understood, I did not write the file."
        assert executed_calls == []

        # 4) Auto mode -> executes directly without pausing
        client.patch("/api/plugins/mcp/docs", json={"approval_mode": "auto"})
        responses.extend(
            [
                {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "id": "tc_call_3",
                            "type": "function",
                            "function": {
                                "name": "mcp_call_tool",
                                "arguments": json.dumps({"tool_name": "docs.write_doc", "arguments": {"title": "Auto"}}),
                            },
                        }
                    ],
                },
                {"role": "assistant", "content": "Auto-saved!"},
            ]
        )
        r5 = client.post("/api/chat/NVDA", json={"message": "Auto save memo"})
        assert r5.status_code == 200
        assert r5.json()["pending_approval"] is None
        assert r5.json()["assistant"]["content"] == "Auto-saved!"
        assert executed_calls == [("docs.write_doc", {"title": "Auto"})]


def test_mcp_presets_catalog_compile_and_install_api(tmp_path: Path) -> None:
    from app.plugins.mcp_presets import compile_preset_to_payload, list_mcp_presets

    presets = list_mcp_presets(installed_ids={"firecrawl"})
    by_id = {p["preset_id"]: p for p in presets}
    assert by_id["firecrawl"]["installed"] is True
    assert by_id["tavily"]["installed"] is False
    assert len(presets) >= 9

    # 0-field keyless HTTP preset
    fc = compile_preset_to_payload("firecrawl")
    assert fc["transport"] == "http"
    assert fc["url"] == "https://mcp.firecrawl.dev/v2/mcp"
    assert fc["approval_mode"] == "auto"

    # url_param preset + required field check + secret preservation
    with pytest.raises(ValueError, match="Tavily API Key"):
        compile_preset_to_payload("tavily", {})
    tv = compile_preset_to_payload("tavily", {"tavily_api_key": "tvly-secret-123"})
    assert "tavilyApiKey=tvly-secret-123" in tv["url"]
    tv_keep = compile_preset_to_payload("tavily", {"tavily_api_key": ""}, existing_config=tv)
    assert "tavilyApiKey=tvly-secret-123" in tv_keep["url"]

    # arg_positional preset (filesystem) & env preset (notion)
    fs = compile_preset_to_payload("filesystem", {"root_dir": "/tmp/notes"})
    assert fs["args"][-1] == "/tmp/notes"
    assert fs["approval_mode"] == "confirm"
    nt = compile_preset_to_payload("notion", {"notion_token": "ntn_abc"})
    assert nt["env"]["NOTION_TOKEN"] == "ntn_abc"

    # API round-trip
    settings = load_settings(db_path=tmp_path / "mcp_presets.db", worker_enabled=False)
    app = create_app(settings)
    with TestClient(app) as client:
        r0 = client.get("/api/plugins/mcp/presets")
        assert r0.status_code == 200
        assert any(p["preset_id"] == "firecrawl" and not p["installed"] for p in r0.json()["presets"])

        ins = client.post("/api/plugins/mcp/presets/firecrawl/install", json={"values": {}, "auto_sync": False})
        assert ins.status_code == 200
        assert ins.json()["server"]["server_id"] == "firecrawl"

        r1 = client.get("/api/plugins/mcp/presets")
        assert any(p["preset_id"] == "firecrawl" and p["installed"] for p in r1.json()["presets"])

        bad = client.post("/api/plugins/mcp/presets/tavily/install", json={"values": {}, "auto_sync": False})
        assert bad.status_code == 400

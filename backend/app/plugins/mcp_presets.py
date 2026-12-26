from __future__ import annotations

import urllib.parse
from dataclasses import dataclass, field
from typing import Any, Literal

from app.plugins.mcp_client import normalize_server_id

TargetKind = Literal["env", "header", "url_param", "arg", "arg_positional"]


@dataclass(frozen=True, slots=True)
class MCPPresetField:
    name: str
    label: str
    label_zh: str
    target_kind: TargetKind
    target_key: str
    secret: bool = True
    required: bool = True
    placeholder: str = ""
    default: str = ""
    help_text: str = ""
    help_text_zh: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "label": self.label,
            "label_zh": self.label_zh,
            "target_kind": self.target_kind,
            "target_key": self.target_key,
            "secret": self.secret,
            "required": self.required,
            "placeholder": self.placeholder,
            "default": self.default,
            "help_text": self.help_text,
            "help_text_zh": self.help_text_zh,
        }


@dataclass(frozen=True, slots=True)
class MCPPreset:
    preset_id: str
    display_name: str
    display_name_zh: str
    category: Literal["search_web", "docs_notes", "browser_dev", "communication"]
    description: str
    description_zh: str
    transport: Literal["stdio", "http", "sse"]
    brand_abbr: str
    brand_color: str
    command: str = ""
    args: tuple[str, ...] = ()
    url: str = ""
    default_env: dict[str, str] = field(default_factory=dict)
    default_headers: dict[str, str] = field(default_factory=dict)
    default_approval: Literal["auto", "confirm"] = "confirm"
    fields: tuple[MCPPresetField, ...] = ()
    requires: str = ""
    requires_zh: str = ""
    docs_url: str = ""

    def to_dict(self, *, installed: bool = False) -> dict[str, Any]:
        return {
            "preset_id": self.preset_id,
            "display_name": self.display_name,
            "display_name_zh": self.display_name_zh,
            "category": self.category,
            "description": self.description,
            "description_zh": self.description_zh,
            "transport": self.transport,
            "brand_abbr": self.brand_abbr,
            "brand_color": self.brand_color,
            "default_approval": self.default_approval,
            "requires": self.requires,
            "requires_zh": self.requires_zh,
            "docs_url": self.docs_url,
            "installed": installed,
            "fields": [f.to_dict() for f in self.fields],
        }


MCP_PRESETS: tuple[MCPPreset, ...] = (
    MCPPreset(
        preset_id="firecrawl",
        display_name="Firecrawl",
        display_name_zh="Firecrawl 网页抓取",
        category="search_web",
        description="Hosted web search, scraping, and clean article extraction over Streamable HTTP.",
        description_zh="托管式网页搜索、抓取与正文提取服务，免配 Key 即可轻量使用。",
        transport="http",
        brand_abbr="FC",
        brand_color="#EB5E28",
        url="https://mcp.firecrawl.dev/v2/mcp",
        default_approval="auto",
        fields=(),
        requires="Keyless HTTP · No Node.js needed",
        requires_zh="免 Key 远程 HTTP · 无需本机 Node.js",
        docs_url="https://docs.firecrawl.dev/use-cases/developers-mcp",
    ),
    MCPPreset(
        preset_id="parallel_search",
        display_name="Parallel Search",
        display_name_zh="Parallel Search 联网搜索",
        category="search_web",
        description="Lightweight keyless hosted web search and page reading over HTTP.",
        description_zh="轻量免 Key 托管联网搜索与页面读取服务，适合快速补充实时资讯。",
        transport="http",
        brand_abbr="PS",
        brand_color="#2563EB",
        url="https://search.parallel.ai/mcp",
        default_approval="auto",
        fields=(),
        requires="Keyless HTTP · No Node.js needed",
        requires_zh="免 Key 远程 HTTP · 无需本机 Node.js",
        docs_url="https://docs.parallel.ai/integrations/mcp/search-mcp",
    ),
    MCPPreset(
        preset_id="tavily",
        display_name="Tavily AI Search",
        display_name_zh="Tavily AI 搜索",
        category="search_web",
        description="Real-time web search and extraction optimized for AI research agents.",
        description_zh="专为 AI 投研设计的实时全网搜索与正文抽取服务，中文与新闻质量高。",
        transport="http",
        brand_abbr="TV",
        brand_color="#0EA5E9",
        url="https://mcp.tavily.com/mcp/",
        default_approval="auto",
        fields=(
            MCPPresetField(
                name="tavily_api_key",
                label="Tavily API Key",
                label_zh="Tavily API Key",
                target_kind="url_param",
                target_key="tavilyApiKey",
                secret=True,
                required=True,
                placeholder="tvly-...",
                help_text="Free tier at app.tavily.com (1,000 searches/month).",
                help_text_zh="可在 app.tavily.com 免费领取每月 1000 次搜索额度。",
            ),
        ),
        requires="Tavily API Key (free tier)",
        requires_zh="需 Tavily API Key（有免费额度）",
        docs_url="https://docs.tavily.com/documentation/mcp",
    ),
    MCPPreset(
        preset_id="exa",
        display_name="Exa Search",
        display_name_zh="Exa 语义搜索",
        category="search_web",
        description="Neural semantic search ideal for earnings commentary, papers, and company intel.",
        description_zh="语义级搜索引擎，擅长查研报、论文、技术博客与公司深度资料。",
        transport="http",
        brand_abbr="EX",
        brand_color="#4F46E5",
        url="https://mcp.exa.ai/mcp",
        default_approval="auto",
        fields=(
            MCPPresetField(
                name="exa_api_key",
                label="Exa API Key (optional)",
                label_zh="Exa API Key（可选）",
                target_kind="url_param",
                target_key="exaApiKey",
                secret=True,
                required=False,
                placeholder="exa_...",
            ),
        ),
        requires="Remote HTTP · API Key optional",
        requires_zh="远程 HTTP · API Key 可选",
        docs_url="https://docs.exa.ai/reference/exa-mcp",
    ),
    MCPPreset(
        preset_id="filesystem",
        display_name="Filesystem",
        display_name_zh="本地文件夹 (Filesystem)",
        category="docs_notes",
        description="Safely read, search, and write Markdown research memos in a single allowed folder.",
        description_zh="在指定的白名单目录内安全读写、搜索和管理本地研究文档与笔记。",
        transport="stdio",
        brand_abbr="FS",
        brand_color="#0284C7",
        command="npx",
        args=("-y", "@modelcontextprotocol/server-filesystem"),
        default_approval="confirm",
        fields=(
            MCPPresetField(
                name="root_dir",
                label="Allowed Local Folder Path",
                label_zh="授权访问的本地目录路径",
                target_kind="arg_positional",
                target_key="root_dir",
                secret=False,
                required=True,
                placeholder="/Users/you/Documents/research",
                help_text="Only this directory and its subfolders will be accessible.",
                help_text_zh="仅授权该目录及其子目录，请勿填写系统根目录 /。",
            ),
        ),
        requires="Requires local Node.js (npx)",
        requires_zh="需本机安装 Node.js (npx)",
        docs_url="https://github.com/modelcontextprotocol/servers",
    ),
    MCPPreset(
        preset_id="notion",
        display_name="Notion",
        display_name_zh="Notion 文档库",
        category="docs_notes",
        description="Search, read, and create Notion pages and databases for your research memos.",
        description_zh="搜索、读取并写入 Notion 页面和数据库，直接沉淀投研报告。",
        transport="stdio",
        brand_abbr="NT",
        brand_color="#18181B",
        command="npx",
        args=("-y", "@notionhq/notion-mcp-server"),
        default_approval="confirm",
        fields=(
            MCPPresetField(
                name="notion_token",
                label="Notion Integration Token",
                label_zh="Notion Internal Integration Token",
                target_kind="env",
                target_key="NOTION_TOKEN",
                secret=True,
                required=True,
                placeholder="ntn_... or secret_...",
            ),
        ),
        requires="Requires Node.js (npx) & Notion Token",
        requires_zh="需本机 Node.js (npx) 与 Notion Token",
        docs_url="https://github.com/makenotion/notion-mcp-server",
    ),
    MCPPreset(
        preset_id="playwright",
        display_name="Playwright Browser",
        display_name_zh="Playwright 浏览器",
        category="browser_dev",
        description="Control a local browser to inspect dynamic web pages, filings, and IR portals.",
        description_zh="让 AI 控制本地浏览器打开动态网页、IR 页面和财报站点并提取内容。",
        transport="stdio",
        brand_abbr="PW",
        brand_color="#2EAD33",
        command="npx",
        args=("-y", "@playwright/mcp@latest"),
        default_approval="confirm",
        fields=(),
        requires="Requires local Node.js (npx) · No API Key",
        requires_zh="需本机 Node.js (npx) · 无需 API Key",
        docs_url="https://github.com/microsoft/playwright-mcp",
    ),
    MCPPreset(
        preset_id="github",
        display_name="GitHub",
        display_name_zh="GitHub 仓库",
        category="browser_dev",
        description="Read repositories, issues, PRs, and commit history for tech/dev tracking.",
        description_zh="读取仓库代码、检索 Issue/PR 与提交历史，适合跟踪开源与科技标的。",
        transport="stdio",
        brand_abbr="GH",
        brand_color="#334155",
        command="npx",
        args=("-y", "@modelcontextprotocol/server-github"),
        default_approval="confirm",
        fields=(
            MCPPresetField(
                name="github_token",
                label="GitHub Personal Access Token",
                label_zh="GitHub Personal Access Token",
                target_kind="env",
                target_key="GITHUB_PERSONAL_ACCESS_TOKEN",
                secret=True,
                required=True,
                placeholder="ghp_...",
                help_text="Create under GitHub Settings -> Developer settings -> Tokens.",
                help_text_zh="在 GitHub Settings → Developer settings → Personal access tokens 生成。",
            ),
        ),
        requires="Requires Node.js (npx) & GitHub PAT",
        requires_zh="需本机 Node.js (npx) 与 GitHub PAT",
        docs_url="https://github.com/modelcontextprotocol/servers",
    ),
    MCPPreset(
        preset_id="slack",
        display_name="Slack",
        display_name_zh="Slack 协作",
        category="communication",
        description="Read channel messages, search discussions, and post research briefs to Slack.",
        description_zh="读取频道消息、检索历史讨论，或向指定 Slack 频道发送简报。",
        transport="stdio",
        brand_abbr="SL",
        brand_color="#611F69",
        command="npx",
        args=("-y", "@modelcontextprotocol/server-slack"),
        default_approval="confirm",
        fields=(
            MCPPresetField(
                name="slack_bot_token",
                label="Slack Bot Token",
                label_zh="Slack Bot Token",
                target_kind="env",
                target_key="SLACK_BOT_TOKEN",
                secret=True,
                required=True,
                placeholder="xoxb-...",
            ),
            MCPPresetField(
                name="slack_team_id",
                label="Slack Team / Workspace ID",
                label_zh="Slack Team / Workspace ID",
                target_kind="env",
                target_key="SLACK_TEAM_ID",
                secret=False,
                required=True,
                placeholder="T01234567",
            ),
        ),
        requires="Requires Node.js (npx) & Slack Bot Token",
        requires_zh="需本机 Node.js (npx) 与 Slack Bot Token",
        docs_url="https://github.com/modelcontextprotocol/servers",
    ),
)

_PRESETS_BY_ID: dict[str, MCPPreset] = {p.preset_id: p for p in MCP_PRESETS}


def get_mcp_preset(preset_id: str) -> MCPPreset | None:
    return _PRESETS_BY_ID.get((preset_id or "").strip().lower())


def list_mcp_presets(*, installed_ids: set[str] | None = None) -> list[dict[str, Any]]:
    inst = installed_ids or set()
    return [p.to_dict(installed=(p.preset_id in inst)) for p in MCP_PRESETS]


def compile_preset_to_payload(
    preset_id: str,
    values: dict[str, Any] | None = None,
    *,
    approval_mode: str | None = None,
    existing_config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    preset = get_mcp_preset(preset_id)
    if preset is None:
        raise ValueError(f"Unknown MCP preset: {preset_id!r}")

    vals = values or {}
    existing = existing_config or {}
    existing_env = existing.get("env") if isinstance(existing.get("env"), dict) else {}
    existing_headers = existing.get("headers") if isinstance(existing.get("headers"), dict) else {}
    existing_args = [str(a) for a in existing.get("args", [])] if isinstance(existing.get("args"), list) else []
    existing_url_params: dict[str, str] = {}
    if isinstance(existing.get("url"), str) and "?" in existing["url"]:
        existing_url_params = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(existing["url"]).query))

    command = preset.command
    args: list[str] = list(preset.args)
    url = preset.url
    env: dict[str, str] = dict(preset.default_env)
    headers: dict[str, str] = dict(preset.default_headers)
    url_params: dict[str, str] = {}

    for f in preset.fields:
        raw_val = str(vals.get(f.name, "") or "").strip()
        if not raw_val and f.default:
            raw_val = f.default

        # Preserve existing secret on reinstall/reconfigure when left blank or masked
        if f.secret and (not raw_val or "..." in raw_val or set(raw_val) <= {"*"}):
            if f.target_kind == "env" and existing_env.get(f.target_key):
                raw_val = str(existing_env[f.target_key])
            elif f.target_kind == "header" and existing_headers.get(f.target_key):
                raw_val = str(existing_headers[f.target_key])
            elif f.target_kind == "url_param" and existing_url_params.get(f.target_key):
                raw_val = str(existing_url_params[f.target_key])
            elif f.target_kind == "arg" and f.target_key in existing_args:
                idx = existing_args.index(f.target_key)
                if idx + 1 < len(existing_args) and existing_args[idx + 1]:
                    raw_val = existing_args[idx + 1]

        if not raw_val:
            if f.required:
                raise ValueError(f"Missing required field: {f.label}")
            continue

        if f.target_kind == "env":
            env[f.target_key] = raw_val
        elif f.target_kind == "header":
            headers[f.target_key] = raw_val
        elif f.target_kind == "url_param":
            url_params[f.target_key] = raw_val
        elif f.target_kind == "arg":
            args.extend([f.target_key, raw_val])
        elif f.target_kind == "arg_positional":
            args.append(raw_val)

    if url and url_params:
        parsed = urllib.parse.urlsplit(url)
        query_map = dict(urllib.parse.parse_qsl(parsed.query, keep_blank_values=True))
        query_map.update(url_params)
        url = urllib.parse.urlunsplit(
            (parsed.scheme, parsed.netloc, parsed.path, urllib.parse.urlencode(query_map), parsed.fragment)
        )

    final_approval = approval_mode if approval_mode in ("auto", "confirm") else preset.default_approval
    return {
        "server_id": normalize_server_id(preset.preset_id),
        "name": preset.display_name,
        "transport": preset.transport,
        "command": command,
        "args": args,
        "url": url,
        "env": env,
        "headers": headers,
        "enabled": True,
        "approval_mode": final_approval,
        "description": preset.description,
    }

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="./docs/readme-cover-dark.svg" />
  <img alt="Wombat Watcher cover" src="./docs/readme-cover-light.svg" />
</picture>

<div align="center">
  <p>
    English | <a href="./README.zh-CN.md">简体中文</a>
  </p>
  <p>
    <a href="https://github.com/panaceacode/wombat-watcher/actions/workflows/ci.yml"><img src="https://github.com/panaceacode/wombat-watcher/actions/workflows/ci.yml/badge.svg?branch=main" alt="CI" /></a>
    <img src="https://img.shields.io/badge/python-%3E%3D3.11-3776AB?style=flat&logo=python&logoColor=white" alt="Python 3.11+" />
    <img src="https://img.shields.io/badge/Electron-33-47848F?style=flat&logo=electron&logoColor=white" alt="Electron 33" />
    <img src="https://img.shields.io/badge/MCP-supported-18181B?style=flat" alt="MCP supported" />
    <img src="https://img.shields.io/badge/Mode-Analysis%20%26%20Review-10b981?style=flat" alt="Mode: Analysis & Review" />
    <a href="./LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue?style=flat" alt="MIT License" /></a>
    <img src="https://visitor-badge.laobi.icu/badge?page_id=panaceacode.wombat-watcher" alt="Visitors" />
  </p>
  <p>
    <a href="#workbench--watchlist-signal-stream--ai-chat">Features</a> ·
    <a href="#install--quick-start">Quick Start</a> ·
    <a href="./CONTRIBUTING.md">Contributing</a> ·
    <a href="./SECURITY.md">Security</a>
  </p>
</div>

# Wombat Watcher

A desktop workspace for tracking stocks, analyzing news on demand, and reviewing your investment decisions. Built with FastAPI and Electron, it keeps your watchlist, signals, valuation models, and AI research conversations together in one clean place on your machine.

## Workbench — Watchlist, Signal Stream & AI Chat

Organize tickers into custom categories with live quotes (Yahoo Finance, optional IB Gateway, or custom Python quote plugins) and a manual Buy/Sell ledger that tracks cost basis and realized P&L. The center stream pulls news and SEC filings (`8-K`, `10-Q`, `10-K`, `Form 4`) from Finnhub, Yahoo Finance RSS, Google News RSS, and custom feeds with cross-source deduplication, local timestamps, and direct article links. Click **AI Analyze** on any signal for structured commentary, or use the right-hand **AI Research Chat** for a persistent per-ticker conversation backed by research tools and automatic reply-language matching.

<p align="center">
  <img src="./docs/screenshots/workbench.jpg" alt="Wombat Watcher Workbench" width="920" />
</p>

## Macro Calendar & FRED Tracking

Keep upcoming economic releases and key macro indicators alongside your stock watchlist. Wombat Watcher syncs the weekly economic calendar and FRED series automatically, lets you subscribe to the indicators that matter to your holdings, and offers one-click **AI Analyze** to evaluate how a release affects your tickers.

<p align="center">
  <img src="./docs/screenshots/macro-calendar.jpg" alt="Macro Calendar" width="920" />
</p>

## Pluggable Strategies & Valuation Models

Define reusable strategy packs (`strategy.yaml`, `lens.md`, `checklist.md`) that hot-reload as soon as you save. Built-in templates can be cloned, edited, or restored to defaults, and you can mount any external strategy directory. Valuation formulas run through a safe AST-whitelisted `Decimal` evaluator (no `eval()`) with live preview against any ticker in your watchlist.

<p align="center">
  <img src="./docs/screenshots/strategies-valuation.png" alt="Strategies & Valuation" width="920" />
</p>

## Dual-Tier Model Router & Langfuse

Point Wombat Watcher at any OpenAI-compatible API — DeepSeek, Gemini, OpenAI, OpenRouter, or a local Ollama server. Configure a lightweight **fast model** for filtering and a stronger **reasoning model** for deep analysis and chat (plus optional embeddings for hybrid search). Background polling never burns tokens silently (`auto_analyze` defaults to `false`). Optional **Langfuse** tracing lets you inspect tool calls and token usage with automatic secret redaction.

<p align="center">
  <img src="./docs/screenshots/model-router.png" alt="Model Router & Langfuse" width="920" />
</p>

## One-Click MCP Servers

Extend **AI Research Chat** with external **Model Context Protocol (MCP)** servers over `stdio`, `HTTP`, or `SSE`. Install directly from 9 built-in presets (Firecrawl, Parallel Search, Tavily, Exa, Filesystem, Notion, Playwright, GitHub, Slack) or paste a standard `mcpServers` JSON config. Two facade tools (`mcp_tool_search` and `mcp_call_tool`) discover tools on demand so prompts stay compact even with many servers attached.

<p align="center">
  <img src="./docs/screenshots/mcp-catalog.png" alt="MCP Servers" width="920" />
</p>

## Install & Quick Start

Requires **Python 3.11+** (3.12 recommended) and **Node.js 20+** (22 recommended).

```bash
git clone https://github.com/panaceacode/wombat-watcher.git
cd wombat-watcher

# Backend
cd backend
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
# Optional IB Gateway live quotes: .venv/bin/pip install -e ".[ibkr]"

# Desktop
cd ../desktop
npm install

# Launch both backend and Electron client
cd ..
chmod +x scripts/dev.sh
./scripts/dev.sh
```

1. Open **Plugins & Settings → Model Router** and add your LLM endpoint(s).
2. Add tickers to your watchlist, create custom categories, and toggle `news_enabled` per ticker.
3. Click **AI Analyze** on any news card or start a conversation in **AI Research Chat**.

<details>
<summary><b>Headless CLI</b></summary>

```bash
cd backend
.venv/bin/python -m app.cli status   # Inspect DB, tickers, strategies, and queue
.venv/bin/python -m app.cli scan     # Fetch news/SEC feeds and drain queue once
.venv/bin/python -m app.cli drain    # Process pending queued jobs
.venv/bin/python -m app.cli serve    # Run API + background sentinel without UI
```

</details>

<details>
<summary><b>Alert Channels & Extensions</b></summary>

| Extension | Details |
| :--- | :--- |
| **Alert Channels** | macOS native notifications, Bark (iPhone & Apple Watch), Telegram, Feishu, DingTalk, Discord, generic Webhook |
| **Strategy Packs** | `plugins/strategies/<id>/` (built-in) or `data/plugins/strategies/<id>/` (`strategy.yaml`, `lens.md`, `checklist.md`), hot-reloaded |
| **Quote Plugins** | Drop a `.py` file implementing `fetch_quotes` (and optional `stream_quotes`) into `data/plugins/quotes/` — see [`plugins/quotes/README.md`](./plugins/quotes/README.md) |
| **Env Overrides** | Optional settings for ports, polling intervals, and SEC User-Agent live in [`.env.example`](./.env.example) |

</details>

<details>
<summary><b>Testing & Checks</b></summary>

```bash
# Backend
cd backend
.venv/bin/pytest -v

# Desktop
cd desktop
npm run build
npm run check:electron
npm test
```

</details>

---

Contributions are welcome — see [`CONTRIBUTING.md`](./CONTRIBUTING.md) and [`SECURITY.md`](./SECURITY.md). Released under the [MIT License](./LICENSE).  
<sub>For personal stock analysis and review only; no order execution, not investment advice.</sub>

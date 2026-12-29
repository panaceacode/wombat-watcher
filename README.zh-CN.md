<picture>
  <source media="(prefers-color-scheme: dark)" srcset="./docs/readme-cover-dark.svg" />
  <img alt="Wombat Watcher cover" src="./docs/readme-cover-light.svg" />
</picture>

<div align="center">
  <p>
    <a href="./README.md">English</a> | 简体中文
  </p>
  <p>
    <a href="https://github.com/panaceacode/wombat-watcher/actions/workflows/ci.yml"><img src="https://github.com/panaceacode/wombat-watcher/actions/workflows/ci.yml/badge.svg?branch=main" alt="CI" /></a>
    <img src="https://img.shields.io/badge/python-%3E%3D3.11-3776AB?style=flat&logo=python&logoColor=white" alt="Python 3.11+" />
    <img src="https://img.shields.io/badge/Electron-33-47848F?style=flat&logo=electron&logoColor=white" alt="Electron 33" />
    <img src="https://img.shields.io/badge/MCP-supported-18181B?style=flat" alt="MCP supported" />
    <img src="https://img.shields.io/badge/Mode-%E5%88%86%E6%9E%90%E4%B8%8E%E5%A4%8D%E7%9B%98-10b981?style=flat" alt="Mode: 分析与复盘" />
    <a href="./LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue?style=flat" alt="MIT License" /></a>
    <img src="https://visitor-badge.laobi.icu/badge?page_id=panaceacode.wombat-watcher" alt="Visitors" />
  </p>
  <p>
    <a href="#工作台自选池信号流与-ai-对话">功能介绍</a> ·
    <a href="#安装与快速开始">快速开始</a> ·
    <a href="./CONTRIBUTING.md">参与贡献</a> ·
    <a href="./SECURITY.md">安全说明</a>
  </p>
</div>

# Wombat Watcher

一个用于跟踪股票、按需研判新闻和复盘投资决策的桌面工作台。基于 FastAPI 和 Electron 构建，把自选池、信号流、估值模型与 AI 研究对话收纳在本机同一个界面里，所有数据都保存在本地。

## 工作台：自选池、信号流与 AI 对话

左侧支持自定义分类管理自选标的，实时展示行情（Yahoo Finance、可选 IB Gateway 或自定义 Python 行情插件）以及手动 Buy/Sell 台账（自动计算持仓均价与已实现盈亏）。中间聚合 Finnhub、Yahoo Finance RSS、Google News RSS、SEC EDGAR（`8-K`、`10-Q`、`10-K`、`Form 4`）与自定义 RSS/Atom 源，支持跨源去重、本地时区时间显示与一键跳转原文。任意卡片可手动点击 **AI Analyze** 生成结构化分析，右侧 **AI Research Chat** 则为每个标的维护独立持久化对话，支持工具调用并自动匹配你的输入语言。

<p align="center">
  <img src="./docs/screenshots/workbench.jpg" alt="Wombat Watcher 主工作台" width="920" />
</p>

## 宏观日历与 FRED 跟踪

把即将公布的经济数据与关键宏观指标放在自选池旁边一起看。自动同步周度经济日历与 FRED 序列，按需订阅与你持仓相关的指标，并支持一键 **AI Analyze** 评估数据公布对关注标的的影响。

<p align="center">
  <img src="./docs/screenshots/macro-calendar.jpg" alt="宏观日历" width="920" />
</p>

## 可插拔策略与估值模型

通过 `strategy.yaml`、`lens.md`、`checklist.md` 管理可复用的分析策略包，保存即热重载。内置策略支持克隆、编辑与一键恢复默认，也可以挂载任意外部策略目录。估值公式使用安全的 AST 白名单 `Decimal` 求值器（无 `eval()`），支持对自选池中任意标的实时预览计算结果。

<p align="center">
  <img src="./docs/screenshots/strategies-valuation.png" alt="策略与估值模型" width="920" />
</p>

## 双档模型路由与 Langfuse

兼容任意 OpenAI 协议端点——DeepSeek、Gemini、OpenAI、OpenRouter 或本地 Ollama。可以分别为降噪筛选配置 **fast model**、为深度分析与对话配置 **reasoning model**（可选配置 Embedding 开启混合检索）。后台轮询默认不调用大模型（`auto_analyze` 默认关闭），避免静默消耗 Token；可选接入 **Langfuse** 查看工具调用轨迹与 Token 消耗（内置密钥脱敏）。

<p align="center">
  <img src="./docs/screenshots/model-router.png" alt="双档模型路由与 Langfuse" width="920" />
</p>

## 一键接入 MCP 服务

支持通过 `stdio`、`HTTP`、`SSE` 接入外部 **Model Context Protocol (MCP)** 服务，为 **AI Research Chat** 扩展更多工具。内置 9 个一键安装预设（Firecrawl、Parallel Search、Tavily、Exa、Filesystem、Notion、Playwright、GitHub、Slack），也支持直接粘贴标准 `mcpServers` JSON 配置。底层通过 `mcp_tool_search` 与 `mcp_call_tool` 按需发现工具，挂载再多服务也不会撑爆上下文。

<p align="center">
  <img src="./docs/screenshots/mcp-catalog.png" alt="MCP 服务预设目录" width="920" />
</p>

## 安装与快速开始

需要 **Python 3.11+**（推荐 3.12）和 **Node.js 20+**（推荐 22）。

```bash
git clone https://github.com/panaceacode/wombat-watcher.git
cd wombat-watcher

# 后端
cd backend
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
# 可选：IB Gateway 实时行情支持：.venv/bin/pip install -e ".[ibkr]"

# 桌面端
cd ../desktop
npm install

# 一键启动后端与 Electron 客户端
cd ..
chmod +x scripts/dev.sh
./scripts/dev.sh
```

1. 打开 **Plugins & Settings → Model Router** 配置你的模型接口。
2. 在自选池中添加股票、创建自定义分类，按需开关每个标的的 `news_enabled`。
3. 点击新闻卡片上的 **AI Analyze** 生成研判，或在右侧 **AI Research Chat** 发起对话。

<details>
<summary><b>Headless CLI</b></summary>

```bash
cd backend
.venv/bin/python -m app.cli status   # 查看数据库、标的、策略与队列状态
.venv/bin/python -m app.cli scan     # 拉取新闻/SEC 并消费队列
.venv/bin/python -m app.cli drain    # 处理队列待办任务
.venv/bin/python -m app.cli serve    # 无界面启动 API + 后台哨兵
```

</details>

<details>
<summary><b>推送渠道与扩展方式</b></summary>

| 扩展点 | 说明 |
| :--- | :--- |
| **推送渠道** | macOS 原生通知、Bark（iPhone & Apple Watch）、Telegram、飞书、钉钉、Discord、通用 Webhook |
| **策略包** | `plugins/strategies/<id>/`（内置）或 `data/plugins/strategies/<id>/`（`strategy.yaml`、`lens.md`、`checklist.md`），热重载 |
| **行情插件** | 在 `data/plugins/quotes/` 放入实现 `fetch_quotes`（及可选 `stream_quotes`）的 `.py` 文件，详见 [`plugins/quotes/README.md`](./plugins/quotes/README.md) |
| **环境变量** | 端口、轮询间隔、SEC User-Agent 等可选覆盖项见 [`.env.example`](./.env.example) |

</details>

<details>
<summary><b>测试与检查</b></summary>

```bash
# 后端
cd backend
.venv/bin/pytest -v

# 桌面端
cd desktop
npm run build
npm run check:electron
npm test
```

</details>

---

欢迎提交 Issue / PR，详见 [`CONTRIBUTING.md`](./CONTRIBUTING.md) 与 [`SECURITY.md`](./SECURITY.md)。基于 [MIT License](./LICENSE) 开源。  
<sub>仅供个人股票分析与复盘参考，不提供下单执行，不构成投资建议。</sub>

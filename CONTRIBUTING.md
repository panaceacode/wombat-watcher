# Contributing to Wombat Watcher

Thank you for your interest in contributing! Before opening a PR, please keep our core principle in mind: **Wombat Watcher is strictly read-only — no trade execution, no broker order APIs, and no credential sync.**

## Local Development Setup

### Prerequisites
- Python 3.11+ (3.12 recommended)
- Node.js 20+ (22 recommended)
- macOS, Linux, or Windows (desktop tray notifications are tuned for macOS first)

### 1. Backend

```bash
cd backend
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
```

Optional read-only IB Gateway quote support:

```bash
.venv/bin/pip install -e ".[ibkr]"
```

### 2. Desktop Client

```bash
cd desktop
npm install
```

### 3. Run Both Together

```bash
chmod +x scripts/dev.sh
./scripts/dev.sh
```

## Running Tests & Checks

```bash
# Backend unit & integration tests
cd backend
.venv/bin/pytest -v

# Desktop type-check, build, Electron syntax check, and verification suite
cd desktop
npm run build
npm run check:electron
npm test
```

## Extending Wombat Watcher

### Custom Strategy Packs
Strategy packs live under `plugins/strategies/<id>/` (built-in) or `data/plugins/strategies/<id>/` (user-created) and consist of:
- `strategy.yaml` — metadata, valuation formula (AST-validated `Decimal` expression, no `eval()`), and trigger defaults
- `lens.md` — analytical lens instructions
- `checklist.md` — structured checklist prompts

### Custom Quote Providers
Drop a `.py` file implementing `fetch_quotes` (and optionally `stream_quotes`) into `data/plugins/quotes/`. See [`plugins/quotes/README.md`](./plugins/quotes/README.md) for the exact interface.

### Database Migrations
Add a new numbered file under `backend/app/storage/migrations/` (`NNNN_short_description.sql`, or a `.py` file exposing `upgrade(conn)` for complex data backfills). Never edit an already-merged migration file — see [`backend/app/storage/migrations/README.md`](./backend/app/storage/migrations/README.md).

## Conventions

- Keep changes minimal, focused, and well-tested.
- Keep **English and Simplified Chinese** i18n keys and placeholders in sync inside `desktop/src/i18n/messages.ts`.
- Never commit `data/`, `.env`, API keys, or personal databases.
- Never use `eval()` for valuation expressions; always go through the AST `Decimal` evaluator in `backend/app/harness/financial_math.py`.

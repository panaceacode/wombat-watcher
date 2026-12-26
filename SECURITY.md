# Security Policy

## Scope & Strict Read-Only Design

Wombat Watcher is strictly a **read-only market research and alerting workbench**. It does **not** execute trades, place orders, or integrate with brokerage order APIs. Any brokerage integration (such as IB Gateway) is limited to read-only market quotes.

## How Your Data & Keys Are Stored

- Your watchlist, manual trade ledger, notes, signals, and settings are stored in a single SQLite file on your machine (`data/wombat_watcher.db`, or under `$WOMBAT_WATCHER_HOME`).
- API keys (LLM providers, Finnhub, optional Langfuse, alert channels) are stored locally in that SQLite database. They are **never** sent to any Wombat Watcher server — there is no Wombat Watcher cloud backend.
- Outbound requests go only to the public data feeds, LLM APIs, MCP servers, notification channels, and observability endpoints you explicitly configure.
- The backend binds to `127.0.0.1` by default. Do not expose it directly to the public internet without adding authentication and TLS.

## Reporting a Vulnerability

If you discover a security issue (for example, secret leakage, path traversal, unsafe plugin execution, or command injection in MCP/alert handling), please **do not** disclose it publicly first.

Please report it privately via **GitHub Security Advisories** ("Security" → "Report a vulnerability" in this repository) with:
- A concise description of the issue and potential impact
- Steps to reproduce or a minimal proof of concept
- Any suggested mitigation (optional)

We will acknowledge receipt and coordinate a fix before public disclosure.

import type {
  ActionEntry,
  AnalysisFact,
  BehaviorInsight,
  CalendarRelease,
  ChatMessage,
  ChatSendResponse,
  ChatStreamEvent,
  HealthInfo,
  LangfusePublicConfig,
  MacroSubscription,
  MCPServerConfig,
  MCPPreset,
  MCPToolInfo,
  NotifierConfig,
  PriceTrigger,
  ProviderConfig,
  QueueItem,
  QuoteProvidersResponse,
  Signal,
  SourceConfig,
  StrategyPack,
  ThoughtNote,
  TickerProfile,
  TrajectoryEntry,
  ValuationResult,
  ValuationSpec,
} from "../types";

declare global {
  interface Window {
    wombatDesktop?: {
      getApiBase: () => Promise<string>;
      setLocale?: (locale: "en" | "zh") => Promise<void>;
      onFocusSymbol: (cb: (symbol: string | null) => void) => () => void;
    };
  }
}

let resolvedBase = "http://127.0.0.1:8765";

export async function initApiBase(): Promise<void> {
  if (window.wombatDesktop?.getApiBase) {
    try {
      resolvedBase = await window.wombatDesktop.getApiBase();
      return;
    } catch {
      // fallback
    }
  }
  if (window.location.protocol.startsWith("http") && window.location.port === "5173") {
    resolvedBase = "";
  }
}

export function getApiBase(): string {
  return resolvedBase;
}

async function req<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${resolvedBase}${path}`, {
    ...init,
    signal: init?.signal ?? AbortSignal.timeout(15000),
    headers: {
      "Content-Type": "application/json",
      ...(init?.headers || {}),
    },
  });
  if (!res.ok) {
    const text = await res.text().catch(() => "");
    throw new Error(text || `HTTP ${res.status}`);
  }
  return res.json() as Promise<T>;
}

async function readSsePost(
  url: string,
  body: Record<string, unknown>,
  onEvent: (ev: ChatStreamEvent) => void,
  signal?: AbortSignal
): Promise<void> {
  const res = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
    signal,
  });
  if (!res.ok) {
    const text = await res.text().catch(() => "");
    let msg = text || `HTTP ${res.status}`;
    try {
      const parsed = JSON.parse(text);
      if (parsed && typeof parsed.detail === "string") msg = parsed.detail;
    } catch {
      // keep raw text
    }
    throw new Error(msg);
  }
  const reader = res.body?.getReader();
  if (!reader) throw new Error("Streaming response body unavailable");
  const decoder = new TextDecoder("utf-8");
  let buffer = "";
  while (true) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    let boundary = buffer.indexOf("\n\n");
    while (boundary >= 0) {
      const rawBlock = buffer.slice(0, boundary);
      buffer = buffer.slice(boundary + 2);
      let eventName = "";
      const dataLines: string[] = [];
      for (const line of rawBlock.split("\n")) {
        if (line.startsWith("event:")) eventName = line.slice(6).trim();
        else if (line.startsWith("data:")) dataLines.push(line.slice(5).trim());
      }
      if (dataLines.length > 0) {
        try {
          const parsed = JSON.parse(dataLines.join("\n")) as ChatStreamEvent;
          if (!parsed.event && eventName) parsed.event = eventName as ChatStreamEvent["event"];
          onEvent(parsed);
        } catch {
          // ignore malformed chunk
        }
      }
      boundary = buffer.indexOf("\n\n");
    }
  }
}

export const api = {
  health: () => req<HealthInfo>("/healthz"),
  listWatchlist: () => req<TickerProfile[]>("/api/watchlist"),
  listCategories: () => req<{ categories: string[] }>("/api/watchlist/categories"),
  createCategory: (name: string) =>
    req<{ categories: string[] }>("/api/watchlist/categories", {
      method: "POST",
      body: JSON.stringify({ name }),
    }),
  deleteCategory: (name: string) =>
    req<{ deleted: boolean; categories: string[] }>(
      `/api/watchlist/categories/${encodeURIComponent(name)}`,
      { method: "DELETE" }
    ),
  lookupTicker: (symbol: string) =>
    req<{ symbol: string; name: string; sector: string; found: boolean; source: string | null }>(
      `/api/watchlist/lookup/${encodeURIComponent(symbol)}`
    ),
  addTicker: (payload: Partial<TickerProfile> & { symbol: string; auto_fill?: boolean }) =>
    req<TickerProfile>("/api/watchlist", { method: "POST", body: JSON.stringify(payload) }),
  updateTicker: (symbol: string, patch: Record<string, unknown>) =>
    req<TickerProfile>(`/api/watchlist/${encodeURIComponent(symbol)}`, {
      method: "PATCH",
      body: JSON.stringify(patch),
    }),
  deleteTicker: (symbol: string) =>
    req<{ deleted: boolean; symbol: string }>(`/api/watchlist/${encodeURIComponent(symbol)}`, {
      method: "DELETE",
    }),
  refreshQuotes: () => req<{ updated: number; triggered: number; warnings: string[] }>("/api/watchlist/refresh-quotes", { method: "POST" }),

  listTriggers: (symbol?: string) =>
    req<PriceTrigger[]>(`/api/triggers${symbol ? `?symbol=${encodeURIComponent(symbol)}` : ""}`),
  createTrigger: (payload: Omit<PriceTrigger, "trigger_id" | "last_triggered_at" | "created_at">) =>
    req<PriceTrigger>("/api/triggers", { method: "POST", body: JSON.stringify(payload) }),
  deleteTrigger: (id: string) =>
    req<{ deleted: boolean }>(`/api/triggers/${encodeURIComponent(id)}`, { method: "DELETE" }),

  listSignals: (params?: { symbol?: string; min_impact?: number; strategy_id?: string }) => {
    const q = new URLSearchParams();
    if (params?.symbol) q.set("symbol", params.symbol);
    if (params?.min_impact !== undefined) q.set("min_impact", String(params.min_impact));
    if (params?.strategy_id) q.set("strategy_id", params.strategy_id);
    const qs = q.toString();
    return req<Signal[]>(`/api/signals${qs ? `?${qs}` : ""}`);
  },
  scanSources: () =>
    req<{ inserted_events: number; deduped_events?: number; queued_jobs: number; drained_jobs: number; warnings: string[] }>(
      "/api/signals/scan?drain_now=true",
      { method: "POST", signal: AbortSignal.timeout(60000) }
    ),
  analyzeEvent: (eventId: string, symbol: string, strategy_id: string) =>
    req<{ signal: Signal | null }>(`/api/signals/${encodeURIComponent(eventId)}/analyze`, {
      method: "POST",
      body: JSON.stringify({ symbol, strategy_id, drain_now: false }),
    }),
  listFacts: (symbol: string) => req<AnalysisFact[]>(`/api/signals/${encodeURIComponent(symbol)}/facts`),

  listMacro: () => req<MacroSubscription[]>("/api/macro"),
  listMacroCalendar: () => req<CalendarRelease[]>("/api/macro/calendar"),
  syncFred: () =>
    req<{ updated: number; calendar_events?: number; warnings: string[]; synced_at: string }>(
      "/api/macro/sync",
      { method: "POST", signal: AbortSignal.timeout(60000) }
    ),
  updateMacro: (macroId: string, patch: Partial<MacroSubscription>) =>
    req<MacroSubscription>(`/api/macro/${encodeURIComponent(macroId)}`, {
      method: "PATCH",
      body: JSON.stringify(patch),
    }),
  triggerMacro: (macroId: string, actual_value?: string) =>
    req<{ drained_jobs: number }>(`/api/macro/${encodeURIComponent(macroId)}/trigger`, {
      method: "POST",
      body: JSON.stringify({ actual_value, drain_now: true }),
      signal: AbortSignal.timeout(90000),
    }),

  listNotes: (symbol?: string) =>
    req<ThoughtNote[]>(`/api/journal/notes${symbol ? `?symbol=${encodeURIComponent(symbol)}` : ""}`),
  createNote: (payload: { symbol?: string; title: string; content: string; tags?: string[] }) =>
    req<ThoughtNote>("/api/journal/notes", { method: "POST", body: JSON.stringify(payload) }),
  deleteNote: (noteId: string) =>
    req<{ deleted: boolean }>(`/api/journal/notes/${encodeURIComponent(noteId)}`, { method: "DELETE" }),
  listActions: (symbol?: string) =>
    req<ActionEntry[]>(`/api/journal/actions${symbol ? `?symbol=${encodeURIComponent(symbol)}` : ""}`),
  createAction: (payload: {
    symbol: string;
    action_type: ActionEntry["action_type"];
    price: number;
    shares: number;
    rationale: string;
    checklist: { item: string; checked: boolean }[];
    sync_holding: boolean;
  }) => req<ActionEntry>("/api/journal/actions", { method: "POST", body: JSON.stringify(payload) }),
  deleteAction: (actionId: string) =>
    req<{ deleted: boolean; action_id: string; symbol: string }>(
      `/api/journal/actions/${encodeURIComponent(actionId)}`,
      { method: "DELETE" }
    ),
  searchHistory: (q: string, symbol?: string) => {
    const sp = new URLSearchParams({ q });
    if (symbol) sp.set("symbol", symbol);
    return req<{ doc_id: string; doc_type: string; symbol: string; title: string; snippet: string }[]>(
      `/api/journal/search?${sp.toString()}`
    );
  },
  listBehaviorInsights: () => req<BehaviorInsight[]>("/api/journal/behavior-mirror"),
  generateBehaviorInsights: () =>
    req<BehaviorInsight[]>("/api/journal/behavior-mirror", {
      method: "POST",
      signal: AbortSignal.timeout(90000),
    }),

  getChatHistory: (symbol: string) => req<ChatMessage[]>(`/api/chat/${encodeURIComponent(symbol)}`),
  sendChat: (symbol: string, message: string, strategy_id?: string) =>
    req<ChatSendResponse>(`/api/chat/${encodeURIComponent(symbol)}`, {
      method: "POST",
      body: JSON.stringify({ message, strategy_id }),
      signal: AbortSignal.timeout(120000),
    }),
  resolveChatApproval: (approvalId: string, approved: boolean) =>
    req<ChatSendResponse>(`/api/chat/approvals/${encodeURIComponent(approvalId)}`, {
      method: "POST",
      body: JSON.stringify({ approved }),
      signal: AbortSignal.timeout(120000),
    }),
  clearChat: (symbol: string) =>
    req<{ cleared: number; symbol: string }>(`/api/chat/${encodeURIComponent(symbol)}`, {
      method: "DELETE",
    }),
  streamChat: async (
    symbol: string,
    message: string,
    strategy_id: string | undefined,
    onEvent: (ev: ChatStreamEvent) => void,
    signal?: AbortSignal
  ): Promise<void> => {
    await readSsePost(
      `${resolvedBase}/api/chat/${encodeURIComponent(symbol)}/stream`,
      { message, strategy_id },
      onEvent,
      signal
    );
  },
  streamChatApproval: async (
    approvalId: string,
    approved: boolean,
    onEvent: (ev: ChatStreamEvent) => void,
    signal?: AbortSignal
  ): Promise<void> => {
    await readSsePost(
      `${resolvedBase}/api/chat/approvals/${encodeURIComponent(approvalId)}/stream`,
      { approved },
      onEvent,
      signal
    );
  },
  commitChatNote: (symbol: string, title: string, content: string) =>
    req<ThoughtNote>(`/api/chat/${encodeURIComponent(symbol)}/commit-note`, {
      method: "POST",
      body: JSON.stringify({ title, content }),
    }),

  listStrategies: () =>
    req<{ strategies: StrategyPack[]; external_mounts: string[]; hidden_builtins?: string[] }>(
      "/api/plugins/strategies"
    ),
  createStrategy: (payload: Record<string, unknown>) =>
    req<StrategyPack>("/api/plugins/strategies", { method: "POST", body: JSON.stringify(payload) }),
  updateStrategy: (id: string, payload: Record<string, unknown>) =>
    req<StrategyPack>(`/api/plugins/strategies/${encodeURIComponent(id)}`, {
      method: "PUT",
      body: JSON.stringify(payload),
    }),
  cloneStrategy: (id: string, new_name?: string) =>
    req<StrategyPack>(`/api/plugins/strategies/${encodeURIComponent(id)}/clone`, {
      method: "POST",
      body: JSON.stringify({ new_name }),
    }),
  deleteStrategy: (id: string) =>
    req<{ deleted: boolean }>(`/api/plugins/strategies/${encodeURIComponent(id)}`, { method: "DELETE" }),
  resetStrategy: (id: string) =>
    req<StrategyPack>(`/api/plugins/strategies/${encodeURIComponent(id)}/reset`, { method: "POST" }),
  restoreBuiltinStrategies: () =>
    req<{ strategies: StrategyPack[]; hidden_builtins: string[] }>("/api/plugins/strategies/restore-builtins", {
      method: "POST",
    }),
  mountExternalSkill: (path: string) =>
    req<{ mounted: StrategyPack[]; external_mounts: string[] }>("/api/plugins/strategies/external-mounts", {
      method: "POST",
      body: JSON.stringify({ path }),
    }),
  unmountExternalSkill: (path: string) =>
    req<{ external_mounts: string[] }>(
      `/api/plugins/strategies/external-mounts?path=${encodeURIComponent(path)}`,
      { method: "DELETE" }
    ),
  previewValuation: (symbol: string, valuation: ValuationSpec, strategyId?: string) =>
    req<ValuationResult>("/api/plugins/valuation/preview", {
      method: "POST",
      body: JSON.stringify({
        symbol,
        valuation,
        ...(strategyId ? { strategy_id: strategyId } : {}),
      }),
    }),

  listSources: () => req<SourceConfig[]>("/api/plugins/sources"),
  updateSource: (id: string, patch: Partial<SourceConfig>) =>
    req<SourceConfig>(`/api/plugins/sources/${encodeURIComponent(id)}`, {
      method: "PATCH",
      body: JSON.stringify(patch),
    }),
  addCustomRss: (name: string, url: string, symbols: string[]) =>
    req<SourceConfig>("/api/plugins/sources/custom-rss", {
      method: "POST",
      body: JSON.stringify({ name, url, symbols }),
    }),
  deleteSource: (id: string) =>
    req<{ deleted: boolean }>(`/api/plugins/sources/${encodeURIComponent(id)}`, { method: "DELETE" }),

  getQuoteProviders: () => req<QuoteProvidersResponse>("/api/plugins/quotes"),
  updateQuoteProviders: (payload: { active_provider?: string; configs?: Record<string, Record<string, unknown>> }) =>
    req<QuoteProvidersResponse>("/api/plugins/quotes", { method: "PUT", body: JSON.stringify(payload) }),
  reloadQuoteProviders: () => req<QuoteProvidersResponse>("/api/plugins/quotes/reload", { method: "POST" }),
  testQuoteProvider: (providerId?: string) =>
    req<{ ok: boolean; provider_id: string; message: string }>(
      `/api/plugins/quotes/test${providerId ? `?provider_id=${encodeURIComponent(providerId)}` : ""}`,
      { method: "POST" }
    ),

  listNotifiers: () => req<NotifierConfig[]>("/api/plugins/notifiers"),
  updateNotifier: (id: string, patch: Record<string, unknown>) =>
    req<NotifierConfig>(`/api/plugins/notifiers/${encodeURIComponent(id)}`, {
      method: "PATCH",
      body: JSON.stringify(patch),
    }),
  testNotifier: (id: string) =>
    req<{ ok: boolean; detail: string }>(`/api/plugins/notifiers/${encodeURIComponent(id)}/test`, {
      method: "POST",
    }),

  getProviders: () => req<ProviderConfig>("/api/plugins/providers"),
  updateProviders: (payload: Record<string, unknown>) =>
    req<ProviderConfig>("/api/plugins/providers", { method: "PUT", body: JSON.stringify(payload) }),
  testProvider: (tier = "reasoning_model") =>
    req<{ ok: boolean; mode: string; message: string }>(`/api/plugins/providers/test?tier=${tier}`, {
      method: "POST",
    }),

  listMcpServers: () => req<{ servers: MCPServerConfig[] }>("/api/plugins/mcp"),
  listMcpPresets: () => req<{ presets: MCPPreset[] }>("/api/plugins/mcp/presets"),
  installMcpPreset: (
    presetId: string,
    payload: { values: Record<string, string>; approval_mode?: "auto" | "confirm"; auto_sync?: boolean }
  ) =>
    req<{
      server: MCPServerConfig;
      sync: { ok: boolean; server_id: string; tool_count: number; tools: MCPToolInfo[]; message: string } | null;
    }>(`/api/plugins/mcp/presets/${encodeURIComponent(presetId)}/install`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  saveMcpServer: (payload: Record<string, unknown>) =>
    req<MCPServerConfig>("/api/plugins/mcp", { method: "POST", body: JSON.stringify(payload) }),
  importMcpServers: (json_text: string) =>
    req<{ imported: string[]; servers: MCPServerConfig[] }>("/api/plugins/mcp/import", {
      method: "POST",
      body: JSON.stringify({ json_text }),
    }),
  updateMcpServer: (serverId: string, patch: Record<string, unknown>) =>
    req<MCPServerConfig>(`/api/plugins/mcp/${encodeURIComponent(serverId)}`, {
      method: "PATCH",
      body: JSON.stringify(patch),
    }),
  deleteMcpServer: (serverId: string) =>
    req<{ deleted: boolean; server_id: string }>(`/api/plugins/mcp/${encodeURIComponent(serverId)}`, {
      method: "DELETE",
    }),
  testMcpServer: (serverId: string) =>
    req<{ ok: boolean; server_id: string; tool_count: number; tools: MCPToolInfo[]; message: string }>(
      `/api/plugins/mcp/${encodeURIComponent(serverId)}/test`,
      { method: "POST" }
    ),

  getLangfuse: () => req<LangfusePublicConfig>("/api/plugins/langfuse"),
  updateLangfuse: (payload: Record<string, unknown>) =>
    req<LangfusePublicConfig>("/api/plugins/langfuse", {
      method: "PUT",
      body: JSON.stringify(payload),
    }),
  testLangfuse: (payload?: Record<string, unknown>) =>
    req<{ ok: boolean; host: string; latency_ms: number; error: string }>("/api/plugins/langfuse/test", {
      method: "POST",
      body: payload ? JSON.stringify(payload) : undefined,
    }),

  setUiLocale: (locale: "en" | "zh") =>
    req<{ locale: string }>("/api/plugins/locale", {
      method: "PUT",
      body: JSON.stringify({ locale }),
    }),

  listQueue: () => req<{ stats: Record<string, number>; items: QueueItem[] }>("/api/plugins/queue"),
  drainQueue: () => req<{ processed: number }>("/api/plugins/queue/drain", { method: "POST" }),
  listTrajectory: (symbol?: string) =>
    req<TrajectoryEntry[]>(`/api/plugins/trajectory${symbol ? `?symbol=${encodeURIComponent(symbol)}` : ""}`),
};

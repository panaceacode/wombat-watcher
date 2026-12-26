import { useCallback, useEffect, useRef, useState } from "react";
import { Activity, BookOpen, Calendar, Languages, Plug, RefreshCw } from "lucide-react";
import { api, getApiBase, initApiBase } from "./api/client";
import { JournalView } from "./components/JournalView";
import { MacroView } from "./components/MacroView";
import { PluginsView } from "./components/PluginsView";
import { WorkbenchView } from "./components/WorkbenchView";
import { localizeStrategy, useI18n, type Locale } from "./i18n";
import { applyLiveQuoteToTickers } from "./utils/portfolio";
import type {
  ActionEntry,
  AnalysisFact,
  BehaviorInsight,
  CalendarRelease,
  ChatMessage,
  HealthInfo,
  LangfusePublicConfig,
  LiveQuoteEvent,
  MacroSubscription,
  MCPPreset,
  MCPServerConfig,
  NotifierConfig,
  PriceTrigger,
  ProviderConfig,
  QueueItem,
  QuoteProvidersResponse,
  QuoteStatus,
  Signal,
  SourceConfig,
  StrategyPack,
  ThoughtNote,
  TickerProfile,
  TrajectoryEntry,
} from "./types";

type TabKey = "workbench" | "macro" | "journal" | "plugins";

export function App() {
  const { locale, setLocale, t } = useI18n();
  const [tab, setTab] = useState<TabKey>(() => {
    try {
      const saved = window.sessionStorage.getItem("wombat_main_tab");
      if (saved === "workbench" || saved === "macro" || saved === "journal" || saved === "plugins") {
        return saved;
      }
    } catch {
      // ignore storage errors
    }
    return "workbench";
  });

  useEffect(() => {
    try {
      window.sessionStorage.setItem("wombat_main_tab", tab);
    } catch {
      // ignore storage errors
    }
  }, [tab]);
  const [health, setHealth] = useState<HealthInfo | null>(null);
  const [tickers, setTickers] = useState<TickerProfile[]>([]);
  const [categories, setCategories] = useState<string[]>([]);
  const [selectedSymbol, setSelectedSymbol] = useState(() => {
    try {
      return window.sessionStorage.getItem("wombat_selected_symbol") || "NVDA";
    } catch {
      return "NVDA";
    }
  });

  useEffect(() => {
    if (!selectedSymbol) return;
    try {
      window.sessionStorage.setItem("wombat_selected_symbol", selectedSymbol);
    } catch {
      // ignore storage errors
    }
  }, [selectedSymbol]);
  const [signals, setSignals] = useState<Signal[]>([]);
  const [macros, setMacros] = useState<MacroSubscription[]>([]);
  const [macroCalendar, setMacroCalendar] = useState<CalendarRelease[]>([]);
  const [strategies, setStrategies] = useState<StrategyPack[]>([]);
  const [externalMounts, setExternalMounts] = useState<string[]>([]);
  const [hiddenBuiltins, setHiddenBuiltins] = useState<string[]>([]);
  const [sources, setSources] = useState<SourceConfig[]>([]);
  const [quoteProviders, setQuoteProviders] = useState<QuoteProvidersResponse | null>(null);
  const [quoteStatus, setQuoteStatus] = useState<QuoteStatus | null>(null);
  const [pluginsJumpSubTab, setPluginsJumpSubTab] = useState<{
    tab: "strategies" | "sources" | "notifiers" | "providers" | "mcp";
    seq: number;
  } | null>(null);
  const pluginsJumpSeqRef = useRef(0);
  const [notifiers, setNotifiers] = useState<NotifierConfig[]>([]);
  const [providers, setProviders] = useState<ProviderConfig | null>(null);
  const [mcpServers, setMcpServers] = useState<MCPServerConfig[]>([]);
  const [mcpPresets, setMcpPresets] = useState<MCPPreset[]>([]);
  const [langfuseCfg, setLangfuseCfg] = useState<LangfusePublicConfig | null>(null);
  const [triggers, setTriggers] = useState<PriceTrigger[]>([]);
  const [facts, setFacts] = useState<AnalysisFact[]>([]);
  const [chatMessages, setChatMessages] = useState<ChatMessage[]>([]);
  const [notes, setNotes] = useState<ThoughtNote[]>([]);
  const [actions, setActions] = useState<ActionEntry[]>([]);
  const [insights, setInsights] = useState<BehaviorInsight[]>([]);
  const [queueStats, setQueueStats] = useState<Record<string, number>>({});
  const [queueItems, setQueueItems] = useState<QueueItem[]>([]);
  const [trajectory, setTrajectory] = useState<TrajectoryEntry[]>([]);
  const [scanning, setScanning] = useState(false);
  const [toast, setToast] = useState<string | null>(null);
  const [analyzingEventIds, setAnalyzingEventIds] = useState<Record<string, boolean>>({});
  const [autoExpandSignalId, setAutoExpandSignalId] = useState<string | null>(null);
  const [apiReady, setApiReady] = useState(false);
  const detailSeqRef = useRef(0);
  const loadedDetailSymRef = useRef<string | null>(null);
  const strategiesRef = useRef<StrategyPack[]>([]);
  strategiesRef.current = strategies;
  const localeRef = useRef<Locale>(locale);
  localeRef.current = locale;
  const tRef = useRef(t);
  tRef.current = t;

  const showToast = useCallback((msg: string) => {
    setToast(msg);
    setTimeout(() => setToast((cur) => (cur === msg ? null : cur)), 3200);
  }, []);

  const handleAnalyzeSignal = useCallback(
    async (sig: Signal) => {
      setAnalyzingEventIds((prev) => ({ ...prev, [sig.event_id]: true }));
      try {
        await api.analyzeEvent(sig.event_id, sig.symbol, sig.strategy_id);
      } catch (err) {
        setAnalyzingEventIds((prev) => {
          const next = { ...prev };
          delete next[sig.event_id];
          return next;
        });
        showToast(tRef.current("wb.toastReanalyzeFailed", { err: String(err) }));
      }
    },
    [showToast]
  );

  const refreshSelectedTicker = useCallback(
    async (symOverride?: string) => {
      const targetSym = symOverride || selectedSymbol;
      if (!targetSym) return;
      const seq = ++detailSeqRef.current;
      const [trgs, fs, chats] = await Promise.all([
        api.listTriggers(targetSym),
        api.listFacts(targetSym),
        api.getChatHistory(targetSym),
      ]);
      if (seq !== detailSeqRef.current) return;
      loadedDetailSymRef.current = targetSym;
      setTriggers(trgs);
      setFacts(fs);
      setChatMessages(chats);
    },
    [selectedSymbol]
  );

  const refreshAll = useCallback(async (symOverride?: string) => {
    const activeSym = symOverride || selectedSymbol;
    const [h, wl, catsRes, sigs, mac, macCal, strats, srcs, qProv, notifs, prov, mcpRes, mcpPresetsRes, lfRes, nts, acts, ins, q, traj] = await Promise.all([
      api.health(),
      api.listWatchlist(),
      api.listCategories().catch(() => ({ categories: [] as string[] })),
      api.listSignals(),
      api.listMacro(),
      api.listMacroCalendar().catch(() => [] as CalendarRelease[]),
      api.listStrategies(),
      api.listSources(),
      api.getQuoteProviders(),
      api.listNotifiers(),
      api.getProviders(),
      api.listMcpServers().catch(() => ({ servers: [] as MCPServerConfig[] })),
      api.listMcpPresets().catch(() => ({ presets: [] as MCPPreset[] })),
      api.getLangfuse().catch(() => null),
      api.listNotes(),
      api.listActions(),
      api.listBehaviorInsights(),
      api.listQueue(),
      api.listTrajectory(),
    ]);
    setHealth(h);
    setTickers(wl);
    setCategories(catsRes.categories || []);
    setSignals(sigs);
    setMacros(mac);
    setMacroCalendar(macCal);
    setStrategies(strats.strategies);
    setExternalMounts(strats.external_mounts);
    setHiddenBuiltins(strats.hidden_builtins || []);
    setSources(srcs);
    setQuoteProviders(qProv);
    setQuoteStatus(qProv.status || h.quote_status || null);
    setNotifiers(notifs);
    setProviders(prov);
    setMcpServers(mcpRes.servers || []);
    setMcpPresets(mcpPresetsRes.presets || []);
    setLangfuseCfg(lfRes);
    setNotes(nts);
    setActions(acts);
    setInsights(ins);
    setQueueStats(q.stats);
    setQueueItems(q.items);
    setTrajectory(traj);

    const targetSym = wl.some((item) => item.symbol === activeSym) ? activeSym : wl[0]?.symbol;
    if (targetSym) {
      if (targetSym !== activeSym && !symOverride) {
        setSelectedSymbol(targetSym);
      } else if (symOverride && targetSym !== selectedSymbol) {
        setSelectedSymbol(targetSym);
      }
      const seq = ++detailSeqRef.current;
      const [trgs, fs, chats] = await Promise.all([
        api.listTriggers(targetSym),
        api.listFacts(targetSym),
        api.getChatHistory(targetSym),
      ]);
      if (seq !== detailSeqRef.current) return;
      loadedDetailSymRef.current = targetSym;
      setTriggers(trgs);
      setFacts(fs);
      setChatMessages(chats);
    } else {
      loadedDetailSymRef.current = null;
      setSelectedSymbol("");
      setTriggers([]);
      setFacts([]);
      setChatMessages([]);
    }
  }, [selectedSymbol]);

  useEffect(() => {
    (async () => {
      await initApiBase();
      try {
        await refreshAll(selectedSymbol || "NVDA");
      } catch (err) {
        showToast(t("toast.backendConnectFailed", { err: String(err) }));
      } finally {
        setApiReady(true);
      }
    })();
  }, []);

  useEffect(() => {
    if (!apiReady) return;
    void api.setUiLocale(locale).catch(() => {});
  }, [apiReady, locale]);

  useEffect(() => {
    if (!apiReady || !selectedSymbol) return;
    if (loadedDetailSymRef.current === selectedSymbol) return;
    let cancelled = false;
    const seq = ++detailSeqRef.current;
    Promise.all([
      api.listTriggers(selectedSymbol),
      api.listFacts(selectedSymbol),
      api.getChatHistory(selectedSymbol),
    ])
      .then(([trgs, fs, chats]) => {
        if (cancelled || seq !== detailSeqRef.current) return;
        loadedDetailSymRef.current = selectedSymbol;
        setTriggers(trgs);
        setFacts(fs);
        setChatMessages(chats);
      })
      .catch((err) => {
        if (cancelled || seq !== detailSeqRef.current) return;
        showToast(t("toast.tickerDetailFailed", { symbol: selectedSymbol, err: String(err) }));
      });
    return () => {
      cancelled = true;
    };
  }, [apiReady, selectedSymbol, showToast, t]);

  // Subscribe to real-time SSE live quote updates from backend
  useEffect(() => {
    if (!apiReady || typeof EventSource === "undefined") return;
    const es = new EventSource(`${getApiBase()}/api/quotes/stream`);
    const onStatus = (evt: MessageEvent) => {
      try {
        const st = JSON.parse(evt.data) as QuoteStatus;
        setQuoteStatus(st);
      } catch {
        // ignore malformed status frame
      }
    };
    const onQuote = (evt: MessageEvent) => {
      try {
        const tick = JSON.parse(evt.data) as LiveQuoteEvent;
        setTickers((prev) => applyLiveQuoteToTickers(prev, tick));
        setQuoteStatus((prev) =>
          prev
            ? {
                ...prev,
                connected: true,
                market_state: tick.market_state || prev.market_state,
                last_tick_at: tick.updated_at || prev.last_tick_at,
                error: null,
              }
            : prev
        );
      } catch {
        // ignore malformed quote frame
      }
    };
    const onSignal = (evt: MessageEvent) => {
      try {
        const incoming = JSON.parse(evt.data) as Signal;
        if (!incoming || !incoming.signal_id) return;
        const incomingIsReal =
          Boolean((incoming.analysis_md || "").trim()) &&
          !incoming.analysis_md.startsWith("AI analysis is manual-only") &&
          !incoming.analysis_md.startsWith("Impact score is below") &&
          !incoming.analysis_md.startsWith("Reasoning model is not configured");
        setSignals((prev) => {
          const idx = prev.findIndex((s) => s.signal_id === incoming.signal_id);
          if (idx >= 0) {
            const next = [...prev];
            next[idx] = incoming;
            return next;
          }
          const filtered = incomingIsReal
            ? prev.filter(
                (s) =>
                  !(
                    s.event_id === incoming.event_id &&
                    s.symbol === incoming.symbol &&
                    (!(s.analysis_md || "").trim() ||
                      s.analysis_md.startsWith("AI analysis is manual-only") ||
                      s.analysis_md.startsWith("Impact score is below") ||
                      s.analysis_md.startsWith("Reasoning model is not configured"))
                  )
              )
            : prev;
          return [incoming, ...filtered].slice(0, 120);
        });
      } catch {
        // ignore malformed signal frame
      }
    };
    const onAnalysisStatus = (evt: MessageEvent) => {
      try {
        const st = JSON.parse(evt.data) as {
          status?: "done" | "failed";
          event_id?: string;
          symbol?: string;
          strategy_id?: string;
          signal_id?: string;
          error?: string;
        };
        if (st.event_id) {
          setAnalyzingEventIds((prev) => {
            if (!prev[st.event_id!]) return prev;
            const next = { ...prev };
            delete next[st.event_id!];
            return next;
          });
        }
        if (st.status === "done") {
          if (st.signal_id) setAutoExpandSignalId(st.signal_id);
          const found = strategiesRef.current.find((p) => p.id === st.strategy_id);
          const name = found ? localizeStrategy(localeRef.current, found).name : st.strategy_id || "";
          showToast(tRef.current("wb.toastReanalyzed", { name }));
        } else if (st.status === "failed") {
          showToast(tRef.current("wb.toastReanalyzeFailed", { err: st.error || "Unknown error" }));
        }
      } catch {
        // ignore malformed analysis_status frame
      }
    };
    es.addEventListener("status", onStatus as EventListener);
    es.addEventListener("quote", onQuote as EventListener);
    es.addEventListener("signal", onSignal as EventListener);
    es.addEventListener("analysis_status", onAnalysisStatus as EventListener);
    return () => {
      es.removeEventListener("status", onStatus as EventListener);
      es.removeEventListener("quote", onQuote as EventListener);
      es.removeEventListener("signal", onSignal as EventListener);
      es.removeEventListener("analysis_status", onAnalysisStatus as EventListener);
      es.close();
    };
  }, [apiReady, showToast]);

  // Electron IPC listener for clicking a notification/tray ticker item
  useEffect(() => {
    const offFocus = window.wombatDesktop?.onFocusSymbol?.((sym) => {
      setTab("workbench");
      if (sym) setSelectedSymbol(sym);
    });
    return () => {
      offFocus?.();
    };
  }, []);

  async function handleScan() {
    setScanning(true);
    try {
      const [sRes, qRes] = await Promise.all([api.scanSources(), api.refreshQuotes()]);
      await refreshAll();
      const warnings = [...(sRes.warnings || []), ...(qRes.warnings || [])];
      const warn =
        warnings.length > 0
          ? t("toast.scanWarnSuffix", { count: warnings.length, first: warnings[0] })
          : "";
      showToast(
        t("toast.scanDone", {
          inserted: sRes.inserted_events,
          updated: qRes.updated,
          triggered: qRes.triggered,
          warn,
        })
      );
    } catch (err) {
      showToast(t("toast.scanError", { err: String(err) }));
    } finally {
      setScanning(false);
    }
  }

  return (
    <div className="app-shell">
      <header className="topbar">
        <div className="brand">
          <img src="./wombat-icon.jpg" alt="Wombat Watcher" className="brand-icon" />
          <span className="brand-title">Wombat Watcher</span>
          <span
            className={`live-dot ${health?.status === "ok" ? "" : "amber"}`}
            title={t("topbar.sentinelStatus")}
          />
        </div>

        <nav className="nav-tabs">
          <button className={`nav-tab ${tab === "workbench" ? "active" : ""}`} onClick={() => setTab("workbench")}>
            <Activity size={13} /> {t("nav.workbench")}
          </button>
          <button className={`nav-tab ${tab === "macro" ? "active" : ""}`} onClick={() => setTab("macro")}>
            <Calendar size={13} /> {t("nav.macro")}
          </button>
          <button className={`nav-tab ${tab === "journal" ? "active" : ""}`} onClick={() => setTab("journal")}>
            <BookOpen size={13} /> {t("nav.journal")}
          </button>
          <button className={`nav-tab ${tab === "plugins" ? "active" : ""}`} onClick={() => setTab("plugins")}>
            <Plug size={13} /> {t("nav.plugins")}
          </button>
        </nav>

        <div className="topbar-right">
          <span className="status-chip tabular">
            {t("topbar.queueChip", {
              count: queueStats.pending || 0,
              mode:
                health?.provider_mode === "unconfigured"
                  ? t("topbar.modeUnconfigured")
                  : health?.provider_mode || "offline",
            })}
          </span>
          <label className="lang-select-wrap" title={t("topbar.switchLangTitle")}>
            <Languages size={12} />
            <select
              className="lang-select"
              aria-label={t("topbar.switchLangTitle")}
              value={locale}
              onChange={(e) => setLocale(e.target.value as Locale)}
            >
              <option value="en">English</option>
              <option value="zh">简体中文</option>
            </select>
          </label>
          <button className="btn btn-sm btn-primary" disabled={scanning} onClick={handleScan}>
            <RefreshCw size={12} /> {scanning ? t("topbar.scanning") : t("topbar.scan")}
          </button>
        </div>
      </header>

      <main className="main-area">
        {tab === "workbench" && (
          <WorkbenchView
            tickers={tickers}
            categories={categories}
            selectedSymbol={selectedSymbol}
            onSelectSymbol={setSelectedSymbol}
            signals={signals}
            macros={macros}
            strategies={strategies}
            triggers={triggers}
            facts={facts}
            actions={actions}
            chatMessages={chatMessages}
            onRefreshAll={refreshAll}
            onRefreshSelectedTicker={refreshSelectedTicker}
            onToast={showToast}
            onOpenMacroTab={() => setTab("macro")}
            quoteStatus={quoteStatus}
            sources={sources}
            onScanNow={handleScan}
            scanning={scanning}
            analyzingEventIds={analyzingEventIds}
            autoExpandSignalId={autoExpandSignalId}
            onAnalyzeSignal={handleAnalyzeSignal}
            onOpenSourceSettings={() => {
              pluginsJumpSeqRef.current += 1;
              setPluginsJumpSubTab({ tab: "sources", seq: pluginsJumpSeqRef.current });
              setTab("plugins");
            }}
            onOpenQuoteSettings={() => {
              pluginsJumpSeqRef.current += 1;
              setPluginsJumpSubTab({ tab: "sources", seq: pluginsJumpSeqRef.current });
              setTab("plugins");
            }}
          />
        )}
        {tab === "macro" && (
          <MacroView
            macros={macros}
            calendar={macroCalendar}
            onRefreshAll={refreshAll}
            onToast={showToast}
          />
        )}
        {tab === "journal" && (
          <JournalView
            notes={notes}
            actions={actions}
            insights={insights}
            tickers={tickers}
            onRefreshAll={refreshAll}
            onToast={showToast}
          />
        )}
        {tab === "plugins" && (
          <PluginsView
            tickers={tickers}
            strategies={strategies}
            externalMounts={externalMounts}
            hiddenBuiltins={hiddenBuiltins}
            sources={sources}
            quoteProviders={quoteProviders}
            quoteStatus={quoteStatus}
            jumpSubTab={pluginsJumpSubTab}
            notifiers={notifiers}
            providers={providers}
            mcpServers={mcpServers}
            mcpPresets={mcpPresets}
            langfuse={langfuseCfg}
            queueStats={queueStats}
            queueItems={queueItems}
            trajectory={trajectory}
            onRefreshAll={refreshAll}
            onToast={showToast}
          />
        )}
      </main>

      <footer className="footer">
        <span>{t("footer.disclaimer")}</span>
        <span className="tabular">
          {t("footer.stats", {
            version: health?.version || "0.1.0",
            strategies: strategies.length,
            tickers: tickers.length,
          })}
        </span>
      </footer>

      {toast && <div className="toast">{toast}</div>}
    </div>
  );
}

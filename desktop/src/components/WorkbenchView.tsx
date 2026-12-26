import React, { useEffect, useMemo, useRef, useState } from "react";
import {
  AlertTriangle,
  ArrowUpRight,
  Bell,
  BellOff,
  Check,
  ChevronDown,
  ChevronRight,
  ChevronUp,
  Copy,
  Maximize2,
  Minimize2,
  Plus,
  RefreshCw,
  Send,
  Sparkles,
  Square,
  Trash2,
  Wrench,
  X,
} from "lucide-react";
import { api } from "../api/client";
import { MarkdownBody } from "./MarkdownBody";
import {
  localizeMacro,
  localizeSector,
  localizeSourceName,
  localizeStrategy,
  localizeValuationLabel,
  useI18n,
} from "../i18n";
import { computePortfolioSummary, formatPct, formatShares, formatUsd } from "../utils/portfolio";
import { countFoldedNoise, dedupeSignalsForDisplay, filterSignals } from "../utils/signals";
import { formatLocalDateTime, formatLocalMonthDay } from "../utils/time";
import { parseFiniteNumber, parsePositiveNumber } from "../utils/validation";
import type {
  ActionEntry,
  AnalysisFact,
  ChatMessage,
  ChatMessageTrace,
  ChatStreamEvent,
  ChatTraceStep,
  MacroSubscription,
  MCPToolEvent,
  PendingMCPApproval,
  PriceTrigger,
  QuoteStatus,
  Signal,
  SourceConfig,
  StrategyPack,
  TickerProfile,
  ValuationResult,
} from "../types";

interface Props {
  tickers: TickerProfile[];
  categories?: string[];
  selectedSymbol: string;
  onSelectSymbol: (sym: string) => void;
  signals: Signal[];
  macros: MacroSubscription[];
  strategies: StrategyPack[];
  triggers: PriceTrigger[];
  facts: AnalysisFact[];
  actions?: ActionEntry[];
  chatMessages: ChatMessage[];
  onRefreshAll: () => Promise<void>;
  onRefreshSelectedTicker?: () => Promise<void>;
  onToast: (msg: string) => void;
  onOpenMacroTab: () => void;
  quoteStatus?: QuoteStatus | null;
  sources?: SourceConfig[];
  onScanNow?: () => Promise<void> | void;
  scanning?: boolean;
  analyzingEventIds?: Record<string, boolean>;
  autoExpandSignalId?: string | null;
  onAnalyzeSignal?: (sig: Signal) => Promise<void>;
  onOpenSourceSettings?: () => void;
  onOpenQuoteSettings?: () => void;
}

const RULE_TYPES: PriceTrigger["rule_type"][] = [
  "pct_change_abs",
  "price_above",
  "price_below",
  "valuation_mos_gte",
  "cost_deviation_pct",
];

export function WorkbenchView({
  tickers,
  categories = [],
  selectedSymbol,
  onSelectSymbol,
  signals,
  macros,
  strategies,
  triggers,
  facts,
  actions = [],
  chatMessages,
  onRefreshAll,
  onRefreshSelectedTicker,
  onToast,
  onOpenMacroTab,
  quoteStatus,
  sources = [],
  onScanNow,
  scanning = false,
  analyzingEventIds = {},
  autoExpandSignalId = null,
  onAnalyzeSignal,
  onOpenSourceSettings,
  onOpenQuoteSettings,
}: Props) {
  const { locale, t } = useI18n();
  const refreshTicker = onRefreshSelectedTicker || onRefreshAll;
  const [selectedFilterSymbols, setSelectedFilterSymbols] = useState<string[]>(() => {
    try {
      const raw = window.sessionStorage.getItem("wombat_signal_filters");
      if (raw) {
        const parsed = JSON.parse(raw);
        if (Array.isArray(parsed?.selectedFilterSymbols)) {
          return parsed.selectedFilterSymbols.filter((x: unknown): x is string => typeof x === "string");
        }
      }
    } catch {
      // ignore storage errors
    }
    return [];
  });
  const [tickerMenuOpen, setTickerMenuOpen] = useState(false);
  const tickerMenuRef = useRef<HTMLDivElement | null>(null);
  const [sourceMenuOpen, setSourceMenuOpen] = useState(false);
  const sourceMenuRef = useRef<HTMLDivElement | null>(null);
  const [highImpactOnly, setHighImpactOnly] = useState(() => {
    try {
      const raw = window.sessionStorage.getItem("wombat_signal_filters");
      return Boolean(raw ? JSON.parse(raw)?.highImpactOnly : false);
    } catch {
      return false;
    }
  });
  const [collisionOnly, setCollisionOnly] = useState(() => {
    try {
      const raw = window.sessionStorage.getItem("wombat_signal_filters");
      return Boolean(raw ? JSON.parse(raw)?.collisionOnly : false);
    } catch {
      return false;
    }
  });
  const [directionFilter, setDirectionFilter] = useState<"bullish" | "bearish" | null>(() => {
    try {
      const raw = window.sessionStorage.getItem("wombat_signal_filters");
      const dir = raw ? JSON.parse(raw)?.directionFilter : null;
      return dir === "bullish" || dir === "bearish" ? dir : null;
    } catch {
      return null;
    }
  });
  const [showNoise, setShowNoise] = useState(() => {
    try {
      const raw = window.sessionStorage.getItem("wombat_signal_filters");
      return Boolean(raw ? JSON.parse(raw)?.showNoise : false);
    } catch {
      return false;
    }
  });
  const [visibleLimit, setVisibleLimit] = useState(15);

  useEffect(() => {
    try {
      window.sessionStorage.setItem(
        "wombat_signal_filters",
        JSON.stringify({
          selectedFilterSymbols,
          highImpactOnly,
          collisionOnly,
          directionFilter,
          showNoise,
        })
      );
    } catch {
      // ignore storage errors
    }
  }, [selectedFilterSymbols, highImpactOnly, collisionOnly, directionFilter, showNoise]);
  const [expandedSignal, setExpandedSignal] = useState<string | null>(null);
  const [rightTab, setRightTab] = useState<"chat" | "overview" | "triggers">(() => {
    try {
      const saved = window.localStorage.getItem("wombat_right_tab");
      if (saved === "dossier") return "overview";
      if (saved === "chat" || saved === "overview" || saved === "triggers") return saved;
    } catch {
      // ignore storage errors
    }
    return "chat";
  });

  useEffect(() => {
    try {
      window.localStorage.setItem("wombat_right_tab", rightTab);
    } catch {
      // ignore storage errors
    }
  }, [rightTab]);

  useEffect(() => {
    if (!tickerMenuOpen && !sourceMenuOpen) return;
    const onMouseDown = (e: MouseEvent) => {
      const target = e.target as Node;
      if (tickerMenuOpen && tickerMenuRef.current && !tickerMenuRef.current.contains(target)) {
        setTickerMenuOpen(false);
      }
      if (sourceMenuOpen && sourceMenuRef.current && !sourceMenuRef.current.contains(target)) {
        setSourceMenuOpen(false);
      }
    };
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        setTickerMenuOpen(false);
        setSourceMenuOpen(false);
      }
    };
    document.addEventListener("mousedown", onMouseDown);
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("mousedown", onMouseDown);
      document.removeEventListener("keydown", onKeyDown);
    };
  }, [tickerMenuOpen, sourceMenuOpen]);

  useEffect(() => {
    const valid = new Set(tickers.map((tk) => tk.symbol));
    setSelectedFilterSymbols((prev) => {
      const next = prev.filter((sym) => valid.has(sym));
      return next.length === prev.length ? prev : next;
    });
  }, [tickers]);

  useEffect(() => {
    setVisibleLimit(15);
  }, [selectedFilterSymbols, highImpactOnly, collisionOnly, directionFilter, showNoise]);

  // Profile edit state
  const current = useMemo(
    () => tickers.find((tk) => tk.symbol === selectedSymbol) || tickers[0] || null,
    [tickers, selectedSymbol]
  );
  const [editingProfile, setEditingProfile] = useState(false);
  const [confirmDeleteSym, setConfirmDeleteSym] = useState<string | null>(null);

  // Buy / Sell ledger form & activity undo state
  const [tradeMode, setTradeMode] = useState<"buy" | "sell" | null>(null);
  const [tradeShares, setTradeShares] = useState("");
  const [tradePrice, setTradePrice] = useState("");
  const [tradeNote, setTradeNote] = useState("");
  const [tradeBusy, setTradeBusy] = useState(false);
  const [confirmUndoActionId, setConfirmUndoActionId] = useState<string | null>(null);
  const [showAllActions, setShowAllActions] = useState(false);
  const [pendingApproval, setPendingApproval] = useState<PendingMCPApproval | null>(null);
  const [approvalBusy, setApprovalBusy] = useState(false);
  const [lastToolEvents, setLastToolEvents] = useState<MCPToolEvent[]>([]);
  const [chatExpanded, setChatExpanded] = useState(false);
  const [chatStrategyId, setChatStrategyId] = useState("");
  const [confirmClearChat, setConfirmClearChat] = useState(false);
  const [liveUserMsg, setLiveUserMsg] = useState<ChatMessage | null>(null);
  const [streamingText, setStreamingText] = useState("");
  const [streamingThinking, setStreamingThinking] = useState("");
  const [streamingSteps, setStreamingSteps] = useState<ChatTraceStep[]>([]);
  const [tracesByMsgId, setTracesByMsgId] = useState<Record<string, ChatMessageTrace>>({});
  const [expandedTraces, setExpandedTraces] = useState<Record<string, boolean>>({});
  const [chatError, setChatError] = useState<string | null>(null);
  const chatAbortRef = useRef<AbortController | null>(null);
  const chatBoxRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (rightTab !== "chat" || !chatBoxRef.current) return;
    chatBoxRef.current.scrollTop = chatBoxRef.current.scrollHeight;
  }, [rightTab, chatMessages.length, streamingText, streamingSteps.length, chatError]);

  useEffect(() => {
    chatAbortRef.current?.abort();
    chatAbortRef.current = null;
    setEditingProfile(false);
    setTradeMode(null);
    setConfirmDeleteSym(null);
    setConfirmUndoActionId(null);
    setShowAllActions(false);
    setPendingApproval(null);
    setLastToolEvents([]);
    setConfirmClearChat(false);
    setLiveUserMsg(null);
    setStreamingText("");
    setStreamingThinking("");
    setStreamingSteps([]);
    setChatStrategyId("");
    setChatError(null);
    setChatBusy(false);
    setApprovalBusy(false);
  }, [selectedSymbol]);

  // Manual target fair value override & on-demand model calculator state
  const [draftTargetFv, setDraftTargetFv] = useState("");
  const [calcResult, setCalcResult] = useState<ValuationResult | null>(null);
  const [calcBusy, setCalcBusy] = useState(false);
  useEffect(() => {
    const manual = current?.metrics?.target_fair_value;
    setDraftTargetFv(manual != null && manual > 0 ? String(manual) : "");
  }, [current?.symbol, current?.metrics?.target_fair_value]);
  useEffect(() => {
    setCalcResult(null);
  }, [current?.symbol, current?.default_strategy_id]);

  // Profile (thesis & metrics) edit state
  const [draftThesis, setDraftThesis] = useState("");
  const [draftKill, setDraftKill] = useState("");
  const [draftSector, setDraftSector] = useState("");
  const [draftStrategy, setDraftStrategy] = useState("fundamental-core");
  const [draftMetrics, setDraftMetrics] = useState<Record<string, string>>({
    eps: "",
    forward_eps: "",
    fcf_per_share: "",
    bvps: "",
    roe: "",
  });

  // Add ticker modal
  const [addModalOpen, setAddModalOpen] = useState(false);
  const [newSym, setNewSym] = useState("");
  const [newName, setNewName] = useState("");
  const [newSector, setNewSector] = useState("");
  const [newCategory, setNewCategory] = useState("");
  const [newCollectNews, setNewCollectNews] = useState(true);
  const [addBusy, setAddBusy] = useState(false);
  const [addingCategory, setAddingCategory] = useState(false);
  const [newCategoryName, setNewCategoryName] = useState("");
  const [confirmDeleteCat, setConfirmDeleteCat] = useState<string | null>(null);
  const [lookupBusy, setLookupBusy] = useState(false);
  const [lookupHint, setLookupHint] = useState<string | null>(null);
  const nameTouchedRef = useRef(false);
  const sectorTouchedRef = useRef(false);
  const lookupSeqRef = useRef(0);

  useEffect(() => {
    if (!addModalOpen) {
      setLookupBusy(false);
      setLookupHint(null);
      return;
    }
    const sym = newSym.trim().toUpperCase();
    if (!/^[A-Z][A-Z0-9.-]{0,9}$/.test(sym)) {
      setLookupBusy(false);
      setLookupHint(null);
      return;
    }
    const seq = ++lookupSeqRef.current;
    const timer = window.setTimeout(async () => {
      setLookupBusy(true);
      setLookupHint(t("wb.lookupSearching"));
      try {
        const res = await api.lookupTicker(sym);
        if (seq !== lookupSeqRef.current) return;
        if (res.found) {
          if (!nameTouchedRef.current && res.name) setNewName(res.name);
          if (!sectorTouchedRef.current && res.sector) setNewSector(res.sector);
          setLookupHint(t("wb.lookupFound", { source: res.source === "finnhub" ? "Finnhub" : "Yahoo" }));
        } else {
          setLookupHint(t("wb.lookupNotFound"));
        }
      } catch {
        if (seq !== lookupSeqRef.current) return;
        setLookupHint(t("wb.lookupNotFound"));
      } finally {
        if (seq === lookupSeqRef.current) setLookupBusy(false);
      }
    }, 400);
    return () => window.clearTimeout(timer);
  }, [addModalOpen, newSym, t]);

  // Trigger creation & live quote refresh
  const [newRule, setNewRule] = useState<PriceTrigger["rule_type"]>("valuation_mos_gte");
  const [newThreshold, setNewThreshold] = useState("20");
  const [refreshingQuote, setRefreshingQuote] = useState(false);

  // Chat
  const [chatInput, setChatInput] = useState("");
  const [chatBusy, setChatBusy] = useState(false);

  // Unified watchlist filter, search & collapsible category groups
  const [watchlistFilter, setWatchlistFilter] = useState<"all" | "holding" | "watching">(() => {
    try {
      const saved = window.localStorage.getItem("wombat_watchlist_filter");
      if (saved === "all" || saved === "holding" || saved === "watching") return saved;
    } catch {
      // ignore storage errors
    }
    return "all";
  });
  const [watchlistQuery, setWatchlistQuery] = useState("");
  const [collapsedGroups, setCollapsedGroups] = useState<Record<string, boolean>>(() => {
    try {
      const raw = window.localStorage.getItem("wombat_collapsed_groups");
      if (raw) {
        const parsed = JSON.parse(raw);
        if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
          return parsed as Record<string, boolean>;
        }
      }
    } catch {
      // ignore storage errors
    }
    return {};
  });

  useEffect(() => {
    try {
      window.localStorage.setItem("wombat_watchlist_filter", watchlistFilter);
    } catch {
      // ignore storage errors
    }
  }, [watchlistFilter]);

  useEffect(() => {
    try {
      window.localStorage.setItem("wombat_collapsed_groups", JSON.stringify(collapsedGroups));
    } catch {
      // ignore storage errors
    }
  }, [collapsedGroups]);

  const holdings = useMemo(
    () => tickers.filter((tk) => (tk.shares ?? 0) > 0 || tk.status === "holding"),
    [tickers]
  );
  const watching = useMemo(
    () => tickers.filter((tk) => !((tk.shares ?? 0) > 0 || tk.status === "holding")),
    [tickers]
  );
  const groupedWatchlist = useMemo(() => {
    const base =
      watchlistFilter === "holding"
        ? holdings
        : watchlistFilter === "watching"
        ? watching
        : tickers;
    const q = watchlistQuery.trim().toLowerCase();
    const filtered = q
      ? base.filter((tk) => {
          const locSec = localizeSector(locale, tk.sector || "").toLowerCase();
          return (
            tk.symbol.toLowerCase().includes(q) ||
            (tk.name || "").toLowerCase().includes(q) ||
            (tk.category || "").toLowerCase().includes(q) ||
            (tk.sector || "").toLowerCase().includes(q) ||
            locSec.includes(q)
          );
        })
      : base;

    const map = new Map<string, { key: string; label: string; isUncat: boolean; items: TickerProfile[] }>();
    // Include all user-created categories in user order (empty groups shown in All mode without search)
    if (watchlistFilter === "all" && !q) {
      for (const cat of categories) {
        const clean = cat.trim();
        if (clean && !map.has(clean)) {
          map.set(clean, { key: clean, label: clean, isUncat: false, items: [] });
        }
      }
    }

    const uncatLabel = t("wb.uncategorized");
    const uncatItems: TickerProfile[] = [];
    for (const tk of filtered) {
      const cat = (tk.category || "").trim();
      if (!cat) {
        uncatItems.push(tk);
        continue;
      }
      let grp = map.get(cat);
      if (!grp) {
        grp = { key: cat, label: cat, isUncat: false, items: [] };
        map.set(cat, grp);
      }
      grp.items.push(tk);
    }

    const groups = Array.from(map.values());
    if (uncatItems.length > 0) {
      groups.push({ key: "__uncategorized__", label: uncatLabel, isUncat: true, items: uncatItems });
    }
    for (const g of groups) {
      g.items.sort((a, b) => {
        const aHeld = (a.shares ?? 0) > 0 || a.status === "holding" ? 1 : 0;
        const bHeld = (b.shares ?? 0) > 0 || b.status === "holding" ? 1 : 0;
        if (aHeld !== bHeld) return bHeld - aHeld;
        if (aHeld) {
          const aw = a.position_stats?.weight_pct ?? 0;
          const bw = b.position_stats?.weight_pct ?? 0;
          if (aw !== bw) return bw - aw;
        }
        return a.symbol.localeCompare(b.symbol);
      });
    }
    return groups;
  }, [tickers, categories, holdings, watching, watchlistFilter, watchlistQuery, locale, t]);
  const portfolio = useMemo(() => computePortfolioSummary(tickers), [tickers]);
  const nextMacros = macros
    .filter((m) => m.enabled)
    .sort((a, b) => {
      if (a.next_release_at && b.next_release_at) {
        return a.next_release_at.localeCompare(b.next_release_at);
      }
      if (a.next_release_at) return -1;
      if (b.next_release_at) return 1;
      if (a.actual_value && !b.actual_value) return -1;
      if (!a.actual_value && b.actual_value) return 1;
      return 0;
    })
    .slice(0, 4);

  const dedupedSignals = useMemo(
    () =>
      filterSignals(
        dedupeSignalsForDisplay(signals),
        {
          selectedSymbols: selectedFilterSymbols,
          highImpactOnly,
          collisionOnly,
          direction: directionFilter,
          showNoise,
        },
        expandedSignal
      ),
    [signals, selectedFilterSymbols, highImpactOnly, collisionOnly, directionFilter, showNoise, expandedSignal]
  );

  const foldedCount = useMemo(
    () => countFoldedNoise(signals, selectedFilterSymbols),
    [signals, selectedFilterSymbols]
  );

  const newsSources = useMemo(
    () =>
      sources.filter(
        (s) => s.source_type === "rss" || s.source_type === "sec_edgar" || s.source_type === "finnhub"
      ),
    [sources]
  );
  const enabledNewsSourceCount = newsSources.filter((s) => s.enabled).length;

  const signalCountBySymbol = useMemo(() => {
    const map: Record<string, number> = {};
    for (const s of signals) {
      map[s.symbol] = (map[s.symbol] || 0) + 1;
    }
    return map;
  }, [signals]);

  const hasActiveFilters =
    selectedFilterSymbols.length > 0 ||
    highImpactOnly ||
    collisionOnly ||
    directionFilter !== null ||
    showNoise;

  const displayedSignals = dedupedSignals.slice(0, visibleLimit);
  const remainingSignals = Math.max(0, dedupedSignals.length - displayedSignals.length);

  function sourceShortLabel(sourceId: string | null | undefined): string {
    switch (sourceId) {
      case "rss_yahoo":
        return "Yahoo";
      case "rss_google_news":
        return "Google News";
      case "rss_seeking_alpha":
        return "Seeking Alpha";
      case "rss_cnbc":
        return "CNBC";
      case "rss_marketwatch":
        return "MarketWatch";
      case "sec_edgar":
        return "SEC";
      case "finnhub":
        return "Finnhub";
      case "us_macro_calendar":
        return "Macro";
      case "quote_poller":
        return "Price";
      default:
        return sourceId?.startsWith("rss_custom_") ? "RSS" : sourceId || "";
    }
  }

  async function handleToggleNewsSource(src: SourceConfig) {
    const displayName = localizeSourceName(locale, src.source_id, src.name);
    const nextEnabled = !src.enabled;
    try {
      await api.updateSource(src.source_id, { enabled: nextEnabled });
      await onRefreshAll();
      onToast(
        t("wb.toastSourceToggled", {
          name: displayName,
          state: nextEnabled ? t("plugins.running") : t("plugins.stopped"),
        })
      );
    } catch (err) {
      onToast(t("plugins.toastSourceToggleFailed", { err: String(err) }));
    }
  }

  function resetSignalFilters() {
    setSelectedFilterSymbols([]);
    setHighImpactOnly(false);
    setCollisionOnly(false);
    setDirectionFilter(null);
    setShowNoise(false);
  }

  function toggleFilterSymbol(sym: string) {
    setSelectedFilterSymbols((prev) =>
      prev.includes(sym) ? prev.filter((item) => item !== sym) : [...prev, sym]
    );
  }

  const tickerDropdownLabel =
    selectedFilterSymbols.length === 0
      ? t("wb.filterAll")
      : selectedFilterSymbols.length <= 2
      ? selectedFilterSymbols.join(", ")
      : t("wb.filterTickersCount", { count: selectedFilterSymbols.length });

  function ruleLabel(rule: PriceTrigger["rule_type"]): string {
    return t(`wb.rule.${rule}`);
  }

  function zoneLabel(zone: string | undefined): string {
    if (zone === "undervalued" || zone === "fair" || zone === "overvalued") {
      return t(`wb.zone.${zone}`);
    }
    return t("wb.zone.unknown");
  }

  function strategyDisplayName(strategyId: string): string {
    const found = strategies.find((s) => s.id === strategyId);
    return found ? localizeStrategy(locale, found).name : strategyId;
  }

  function marketStateLabel(state: string | undefined): string {
    const s = (state || "UNKNOWN").toUpperCase();
    if (s === "PRE" || s === "REGULAR" || s === "POST" || s === "CLOSED") {
      return t(`wb.mkt.${s}`);
    }
    return t("wb.mkt.UNKNOWN");
  }

  function formatTickClock(iso: string | null | undefined): string {
    if (!iso) return "";
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return "";
    return d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false });
  }

  function quoteSourceShort(pid: string | undefined): string {
    if (pid === "ibkr_gateway") return "IBKR";
    if (pid === "yahoo") return "Yahoo";
    return pid || "Quote";
  }

  function pnlClass(val: number | null | undefined): string {
    if (val === null || val === undefined || val === 0) return "pnl-flat";
    return val > 0 ? "pnl-pos" : "pnl-neg";
  }

  function openTrade(mode: "buy" | "sell") {
    if (!current) return;
    setTradeMode(mode);
    setTradeShares("");
    setTradePrice(current.last_price != null && current.last_price > 0 ? current.last_price.toFixed(2) : "");
    setTradeNote("");
  }

  async function submitTrade() {
    if (!current || !tradeMode) return;
    const shares = parsePositiveNumber(tradeShares);
    if (shares === null) {
      onToast(t("wb.errPositiveShares"));
      return;
    }
    const price = parsePositiveNumber(tradePrice);
    if (price === null) {
      onToast(t("wb.errPositivePrice"));
      return;
    }
    const held = current.shares ?? 0;
    if (tradeMode === "sell" && shares > held + 1e-9) {
      onToast(t("wb.errSellExceedsHolding", { shares: formatShares(shares), held: formatShares(held) }));
      return;
    }
    setTradeBusy(true);
    try {
      await api.createAction({
        symbol: current.symbol,
        action_type: tradeMode,
        price,
        shares,
        rationale: tradeNote.trim(),
        checklist: [],
        sync_holding: true,
      });
      const loggedSide = tradeMode === "buy" ? t("wb.buyBtn") : t("wb.sellBtn");
      setTradeMode(null);
      setTradeShares("");
      setTradeNote("");
      await onRefreshAll();
      onToast(
        t("wb.toastTradeLogged", {
          side: loggedSide,
          shares: formatShares(shares),
          symbol: current.symbol,
          price: price.toFixed(2),
        })
      );
    } catch (err) {
      onToast(t("wb.toastTradeFailed", { err: String(err) }));
    } finally {
      setTradeBusy(false);
    }
  }

  async function handleUndoAction(actionId: string, symbol: string) {
    try {
      await api.deleteAction(actionId);
      setConfirmUndoActionId(null);
      await onRefreshAll();
      onToast(t("wb.toastActionUndone", { symbol }));
    } catch (err) {
      onToast(t("wb.toastUndoFailed", { err: String(err) }));
    }
  }

  const tickerActions = useMemo(
    () =>
      current
        ? actions.filter((a) => a.symbol === current.symbol && a.action_type !== "hold_review")
        : [],
    [actions, current]
  );

  const tradePreview = useMemo(() => {
    if (!current || !tradeMode) return null;
    const sh = parsePositiveNumber(tradeShares);
    const px = parsePositiveNumber(tradePrice);
    if (sh === null || px === null) return null;
    const curSh = current.shares ?? 0;
    const curCost = current.cost_basis ?? 0;
    if (tradeMode === "buy") {
      const nextSh = curSh + sh;
      const nextCost = curSh > 0 && curCost > 0 ? (curSh * curCost + sh * px) / nextSh : px;
      return { kind: "buy" as const, nextSh, nextCost };
    }
    if (sh > curSh + 1e-9) {
      return { kind: "oversell" as const, sh, held: curSh };
    }
    const estRealized = curCost > 0 ? (px - curCost) * sh : 0;
    const remSh = Math.max(0, curSh - sh);
    return { kind: "sell" as const, estRealized, remSh };
  }, [current, tradeMode, tradeShares, tradePrice]);

  function openEdit() {
    if (!current) return;
    setDraftThesis(current.thesis);
    setDraftKill(current.kill_switch);
    setDraftSector(current.sector || "");
    setDraftStrategy(current.default_strategy_id);
    const m = current.metrics || {};
    setDraftMetrics({
      eps: m.eps != null ? String(m.eps) : "",
      forward_eps: m.forward_eps != null ? String(m.forward_eps) : "",
      fcf_per_share: m.fcf_per_share != null ? String(m.fcf_per_share) : "",
      bvps: m.bvps != null ? String(m.bvps) : "",
      roe: m.roe != null ? String(m.roe) : "",
    });
    setEditingProfile(true);
  }

  async function saveTargetFairValue() {
    if (!current) return;
    const raw = draftTargetFv.trim();
    if (!raw) {
      await clearTargetFairValue();
      return;
    }
    const num = parseFiniteNumber(raw);
    if (num === null || num <= 0) {
      onToast(t("wb.errInvalidTargetFairValue"));
      return;
    }
    try {
      await api.updateTicker(current.symbol, {
        metrics: { target_fair_value: num },
      });
      await onRefreshAll();
      onToast(t("wb.toastTargetFairValueSaved", { symbol: current.symbol }));
    } catch (err) {
      onToast(t("wb.toastSaveFailed", { err: String(err) }));
    }
  }

  async function clearTargetFairValue() {
    if (!current) return;
    try {
      await api.updateTicker(current.symbol, {
        metrics: { target_fair_value: null },
      });
      setDraftTargetFv("");
      await onRefreshAll();
      onToast(t("wb.toastTargetFairValueCleared", { symbol: current.symbol }));
    } catch (err) {
      onToast(t("wb.toastSaveFailed", { err: String(err) }));
    }
  }

  async function runValuationCalc() {
    if (!current || calcBusy) return;
    const strat = strategies.find((s) => s.id === current.default_strategy_id) || strategies[0];
    if (!strat) return;
    setCalcBusy(true);
    try {
      const res = await api.previewValuation(current.symbol, strat.valuation, strat.id);
      setCalcResult(res);
    } catch (err) {
      onToast(t("wb.calcFailed", { err: String(err) }));
    } finally {
      setCalcBusy(false);
    }
  }

  async function applyCalculatedFairValue(val: number) {
    if (!current || !(val > 0)) return;
    setDraftTargetFv(val.toFixed(2));
    try {
      await api.updateTicker(current.symbol, {
        metrics: { target_fair_value: val },
      });
      await onRefreshAll();
      onToast(t("wb.toastTargetFairValueSaved", { symbol: current.symbol }));
    } catch (err) {
      onToast(t("wb.toastSaveFailed", { err: String(err) }));
    }
  }

  async function saveProfile() {
    if (!current) return;
    const parsedMetrics: Record<string, number | null> = {};
    for (const key of ["eps", "forward_eps", "fcf_per_share", "bvps", "roe"]) {
      const raw = (draftMetrics[key] || "").trim();
      if (!raw) {
        if (current.metrics && key in current.metrics) {
          parsedMetrics[key] = null;
        }
        continue;
      }
      const num = parseFiniteNumber(raw);
      if (num === null) {
        onToast(t("wb.errInvalidMetric", { field: key }));
        return;
      }
      parsedMetrics[key] = num;
    }
    try {
      await api.updateTicker(current.symbol, {
        sector: draftSector.trim(),
        default_strategy_id: draftStrategy,
        thesis: draftThesis,
        kill_switch: draftKill,
        metrics: parsedMetrics,
      });
      setEditingProfile(false);
      await onRefreshAll();
      onToast(t("wb.toastProfileSaved", { symbol: current.symbol }));
    } catch (err) {
      onToast(t("wb.toastSaveFailed", { err: String(err) }));
    }
  }

  async function handleDeleteCurrentTicker() {
    if (!current) return;
    const sym = current.symbol;
    try {
      await api.deleteTicker(sym);
      setConfirmDeleteSym(null);
      await onRefreshAll();
      onToast(t("wb.toastTickerDeleted", { symbol: sym }));
    } catch (err) {
      onToast(t("wb.toastTickerDeleteFailed", { err: String(err) }));
    }
  }

  async function handleCreateCategory(e: React.FormEvent) {
    e.preventDefault();
    const clean = newCategoryName.trim();
    if (!clean) return;
    try {
      await api.createCategory(clean);
      setNewCategoryName("");
      setAddingCategory(false);
      await onRefreshAll();
      onToast(t("wb.toastCategoryCreated", { name: clean }));
    } catch (err) {
      onToast(t("wb.toastSaveFailed", { err: String(err) }));
    }
  }

  async function handleDeleteCategory(name: string) {
    try {
      await api.deleteCategory(name);
      setConfirmDeleteCat(null);
      await onRefreshAll();
      onToast(t("wb.toastCategoryDeleted", { name }));
    } catch (err) {
      onToast(t("wb.toastSaveFailed", { err: String(err) }));
    }
  }

  async function handleAssignCategory(symbol: string, category: string) {
    try {
      await api.updateTicker(symbol, { category });
      await onRefreshAll();
      onToast(
        t("wb.toastCategoryMoved", {
          symbol,
          category: category || t("wb.uncategorized"),
        })
      );
    } catch (err) {
      onToast(t("wb.toastSaveFailed", { err: String(err) }));
    }
  }

  async function handleToggleNews(symbol: string, enabled: boolean) {
    try {
      await api.updateTicker(symbol, { news_enabled: enabled });
      await onRefreshAll();
      onToast(
        t(enabled ? "wb.toastNewsEnabled" : "wb.toastNewsDisabled", { symbol })
      );
    } catch (err) {
      onToast(t("wb.toastSaveFailed", { err: String(err) }));
    }
  }

  async function handleAddTicker(e: React.FormEvent) {
    e.preventDefault();
    const sym = newSym.trim().toUpperCase();
    if (!sym || addBusy) return;
    setAddBusy(true);
    try {
      await api.addTicker({
        symbol: sym,
        name: newName.trim(),
        sector: newSector.trim(),
        category: newCategory.trim(),
        news_enabled: newCollectNews,
        status: "watching",
        auto_fill: !newName.trim() || !newSector.trim(),
      });
      setNewSym("");
      setNewName("");
      setNewSector("");
      setNewCategory("");
      setNewCollectNews(true);
      setLookupHint(null);
      nameTouchedRef.current = false;
      sectorTouchedRef.current = false;
      setAddModalOpen(false);
      await onRefreshAll();
      onSelectSymbol(sym);
      onToast(t("wb.toastTickerAdded", { symbol: sym }));
    } catch (err) {
      onToast(t("wb.toastAddFailed", { err: String(err) }));
    } finally {
      setAddBusy(false);
    }
  }

  const refreshTickerRef = useRef(refreshTicker);
  refreshTickerRef.current = refreshTicker;
  useEffect(() => {
    if (!autoExpandSignalId) return;
    setExpandedSignal(autoExpandSignalId);
    void refreshTickerRef.current();
  }, [autoExpandSignalId]);

  async function handleAddTrigger() {
    if (!current) return;
    const thr = newRule === "valuation_mos_gte" ? parseFiniteNumber(newThreshold) : parsePositiveNumber(newThreshold);
    if (thr === null) {
      onToast(newRule === "valuation_mos_gte" ? t("wb.errInvalidThreshold") : t("wb.errPositiveThreshold"));
      return;
    }
    try {
      await api.createTrigger({
        symbol: current.symbol,
        rule_type: newRule,
        threshold: thr,
        strategy_id: current.default_strategy_id,
        cooldown_minutes: 60,
        enabled: true,
        note: ruleLabel(newRule),
      });
      await refreshTicker();
      onToast(t("wb.toastTriggerAdded", { symbol: current.symbol }));
    } catch (err) {
      onToast(t("wb.toastTriggerAddFailed", { err: String(err) }));
    }
  }

  async function handleRefreshQuotes() {
    setRefreshingQuote(true);
    try {
      const res = await api.refreshQuotes();
      await onRefreshAll();
      const warn =
        res.warnings.length > 0
          ? t("toast.scanWarnSuffix", { count: res.warnings.length, first: res.warnings[0] })
          : "";
      onToast(
        t("wb.toastQuoteRefreshed", {
          updated: res.updated,
          triggered: res.triggered,
          warn,
        })
      );
    } catch (err) {
      onToast(t("wb.toastQuoteFailed", { err: String(err) }));
    } finally {
      setRefreshingQuote(false);
    }
  }

  async function consumeChatStream(
    starter: (onEvent: (ev: ChatStreamEvent) => void, signal: AbortSignal) => Promise<void>,
    initialThinking = "",
    initialSteps: ChatTraceStep[] = []
  ) {
    const controller = new AbortController();
    chatAbortRef.current = controller;
    let accText = "";
    let accThinking = initialThinking;
    let accSteps = [...initialSteps];
    setStreamingText(accText);
    setStreamingThinking(accThinking);
    setStreamingSteps(accSteps);

    const onEvent = (ev: ChatStreamEvent) => {
      if (ev.event === "user_saved" && ev.user) {
        setLiveUserMsg(ev.user);
      } else if (ev.event === "thinking_delta" && ev.delta) {
        accThinking += ev.delta;
        setStreamingThinking(accThinking);
      } else if (ev.event === "text_delta" && ev.delta) {
        accText += ev.delta;
        setStreamingText(accText);
      } else if (ev.event === "tool_started") {
        const stepId = ev.id || `${ev.tool_name || "tool"}-${accSteps.length}`;
        accSteps = [
          ...accSteps,
          {
            id: stepId,
            kind: ev.kind || "builtin",
            tool_name: ev.tool_name || "tool",
            status: "running",
            query: ev.query,
            server_id: ev.server_id,
          },
        ];
        setStreamingSteps(accSteps);
      } else if (ev.event === "tool_completed") {
        const stepId = ev.id || "";
        let updated = false;
        accSteps = accSteps.map((st) => {
          if (st.id === stepId) {
            updated = true;
            return {
              ...st,
              status: ev.status || "done",
              duration_ms: ev.duration_ms,
              preview: ev.preview,
              count: ev.count,
            };
          }
          return st;
        });
        if (!updated) {
          accSteps = [
            ...accSteps,
            {
              id: stepId || `done-${accSteps.length}`,
              kind: ev.kind || "builtin",
              tool_name: ev.tool_name || "tool",
              status: ev.status || "done",
              duration_ms: ev.duration_ms,
              preview: ev.preview,
              query: ev.query,
              count: ev.count,
              server_id: ev.server_id,
            },
          ];
        }
        setStreamingSteps(accSteps);
      } else if (ev.event === "needs_approval" && ev.pending_approval) {
        setPendingApproval(ev.pending_approval);
        setLastToolEvents(ev.tool_events || []);
      } else if (ev.event === "done") {
        setPendingApproval(null);
        setLastToolEvents(ev.tool_events || []);
        if (ev.assistant && (accThinking.trim() || accSteps.length > 0)) {
          const msgId = ev.assistant.msg_id;
          const captured: ChatMessageTrace = { thinking: accThinking, steps: accSteps };
          setTracesByMsgId((prev) => ({ ...prev, [msgId]: captured }));
        }
      } else if (ev.event === "error") {
        const msg = ev.message || "stream error";
        setChatError(msg);
        onToast(t("wb.toastChatFailed", { err: msg }));
      }
    };

    try {
      await starter(onEvent, controller.signal);
      await refreshTicker();
    } catch (err) {
      if (err instanceof DOMException && err.name === "AbortError") {
        onToast(t("wb.chatStopped"));
        await refreshTicker();
      } else {
        const msg = String(err);
        setChatError(msg);
        onToast(t("wb.toastChatFailed", { err: msg }));
      }
    } finally {
      if (chatAbortRef.current === controller) chatAbortRef.current = null;
      setLiveUserMsg(null);
      setStreamingText("");
      setStreamingThinking("");
      setStreamingSteps([]);
    }
  }

  async function sendChatMessage(rawText: string) {
    if (!current || !rawText.trim() || chatBusy || approvalBusy) return;
    const text = rawText.trim();
    const activeStratId = chatStrategyId || undefined;
    setChatBusy(true);
    setChatInput("");
    setChatError(null);
    setConfirmClearChat(false);
    try {
      await consumeChatStream((onEvent, signal) =>
        api.streamChat(current.symbol, text, activeStratId, onEvent, signal)
      );
    } finally {
      setChatBusy(false);
    }
  }

  async function handleSendChat(e: React.FormEvent) {
    e.preventDefault();
    await sendChatMessage(chatInput);
  }

  function handleStopChat() {
    chatAbortRef.current?.abort();
  }

  async function handleClearChat() {
    if (!current) return;
    try {
      chatAbortRef.current?.abort();
      await api.clearChat(current.symbol);
      setConfirmClearChat(false);
      setChatError(null);
      setPendingApproval(null);
      setLastToolEvents([]);
      setTracesByMsgId({});
      setExpandedTraces({});
      await refreshTicker();
      onToast(t("wb.chatCleared", { symbol: current.symbol }));
    } catch (err) {
      onToast(t("wb.toastChatFailed", { err: String(err) }));
    }
  }

  async function handleResolveApproval(approved: boolean) {
    if (!pendingApproval || approvalBusy) return;
    const toolName = pendingApproval.tool_name;
    const approvalId = pendingApproval.approval_id;
    setApprovalBusy(true);
    setChatError(null);
    setPendingApproval(null);
    try {
      await consumeChatStream(
        (onEvent, signal) => api.streamChatApproval(approvalId, approved, onEvent, signal),
        streamingThinking,
        streamingSteps
      );
      onToast(t(approved ? "wb.mcpToastApproved" : "wb.mcpToastRejected", { tool: toolName }));
    } finally {
      setApprovalBusy(false);
    }
  }

  async function handleCommitReply(msg: ChatMessage) {
    if (!current) return;
    try {
      await api.commitChatNote(
        current.symbol,
        t("wb.chatNoteTitle", { symbol: current.symbol }),
        msg.content.slice(0, 600)
      );
      onToast(t("wb.toastNoteSaved"));
    } catch (err) {
      onToast(t("wb.toastNoteSaveFailed", { err: String(err) }));
    }
  }

  function renderTickerRow(tk: TickerProfile) {
    const chg = tk.intraday_change_pct;
    const isHeld = (tk.shares ?? 0) > 0;
    const stats = tk.position_stats || {};
    const posValue = stats.market_value ?? stats.cost_value;
    const uPnl = stats.unrealized_pnl;
    const retPct = stats.return_pct;
    const wt = stats.weight_pct;
    const realized = tk.realized_pnl ?? 0;

    return (
      <div
        key={tk.symbol}
        className={`ticker-row ${current?.symbol === tk.symbol ? "selected" : ""}`}
        onClick={() => {
          onSelectSymbol(tk.symbol);
          setEditingProfile(false);
          setTradeMode(null);
        }}
      >
        <div className="ticker-row-top">
          <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
            <span className="ticker-sym">{tk.symbol}</span>
            {tk.news_enabled === false && (
              <span title={t("wb.newsOff")} style={{ color: "var(--text-muted)", display: "inline-flex" }}>
                <BellOff size={10} />
              </span>
            )}
            {isHeld && wt != null && (
              <span className="pill tabular" style={{ padding: "1px 5px", fontSize: 10 }}>
                {wt.toFixed(1)}%
              </span>
            )}
          </div>
          <div style={{ display: "flex", alignItems: "baseline", gap: 5 }} className="tabular">
            <span className="ticker-price">
              {tk.last_price != null ? `$${tk.last_price.toFixed(2)}` : "—"}
            </span>
            {chg != null && (
              <span style={{ fontSize: 10.5 }} className={pnlClass(chg)}>
                {chg > 0 ? "+" : ""}
                {chg.toFixed(2)}%
              </span>
            )}
          </div>
        </div>

        {isHeld ? (
          <>
            <div className="ticker-row-sub tabular">
              <span>
                {t("wb.rowSharesVal", {
                  shares: formatShares(tk.shares),
                  value: formatUsd(posValue),
                })}
              </span>
              {uPnl != null ? (
                <span style={{ fontWeight: 600 }} className={pnlClass(uPnl)}>
                  {formatUsd(uPnl, true)} ({formatPct(retPct, true)})
                </span>
              ) : (
                <span style={{ color: "var(--text-muted)" }}>{t("wb.awaitingQuote")}</span>
              )}
            </div>
          </>
        ) : (
          <div className="ticker-row-sub">
            <span style={{ maxWidth: 140, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
              {tk.name}
            </span>
            {realized !== 0 && (
              <span className={`tabular ${pnlClass(realized)}`} style={{ fontSize: 11, fontWeight: 550 }}>
                {t("wb.rowRealizedShort", { val: formatUsd(realized, true) })}
              </span>
            )}
          </div>
        )}
      </div>
    );
  }

  const isChatWide = chatExpanded && rightTab === "chat";

  return (
    <div className={`workbench ${isChatWide ? "chat-wide" : ""}`}>
      {/* Left Rail: Portfolio Summary + Holdings / Watchlist + Macro */}
      <aside className="pane">
        <div className="pane-header">
          <span className="pane-title">{t("wb.watchlistTitle", { count: tickers.length })}</span>
          <button
            className="btn btn-sm"
            onClick={() => {
              nameTouchedRef.current = false;
              sectorTouchedRef.current = false;
              setLookupHint(null);
              setNewCategory("");
              setNewCollectNews(true);
              setAddModalOpen(true);
            }}
          >
            <Plus size={13} /> {t("wb.add")}
          </button>
        </div>
        <div className="pane-scroll">
          {/* Portfolio Summary Card (Above Holdings) */}
          <div className="portfolio-card">
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 6, marginBottom: 4 }}>
              <span style={{ fontSize: 11, fontWeight: 650, color: "var(--text-secondary)", letterSpacing: "0.02em" }}>
                {t("wb.portfolioTitle")}
              </span>
              <button
                type="button"
                className="pill tabular"
                style={{ fontSize: 10, padding: "1px 6px", cursor: "pointer" }}
                title={quoteStatus?.error || t("wb.quoteBadgeTitle")}
                onClick={() => onOpenQuoteSettings?.()}
              >
                <span
                  className={`live-dot ${quoteStatus?.connected ? "" : "amber"}`}
                  style={{ width: 6, height: 6 }}
                />
                {quoteSourceShort(quoteStatus?.provider_id)} · {marketStateLabel(quoteStatus?.market_state)}
                {quoteStatus?.last_tick_at ? ` · ${formatTickClock(quoteStatus.last_tick_at)}` : ""}
              </button>
            </div>
            {quoteStatus?.error && (
              <div
                style={{ fontSize: 10.5, color: "var(--accent-crimson)", marginBottom: 4, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}
                title={quoteStatus.error}
              >
                {quoteStatus.error}
              </div>
            )}

            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "baseline", marginBottom: 6 }} className="tabular">
              <span style={{ fontSize: 18, fontWeight: 700, letterSpacing: "-0.01em" }}>
                {formatUsd(portfolio.totalPositionValue)}
              </span>
              <span style={{ fontSize: 11, color: "var(--text-muted)" }}>
                {t("wb.portfolioCost", { cost: formatUsd(portfolio.totalCostValue) })}
              </span>
            </div>

            {portfolio.holdingCount === 0 && portfolio.realizedPnl === 0 ? (
              <div style={{ fontSize: 11, color: "var(--text-muted)", lineHeight: 1.4 }}>
                {t("wb.portfolioEmptyHint")}
              </div>
            ) : (
              <div className="tabular" style={{ borderTop: "1px dashed var(--border)", paddingTop: 6 }}>
                <div className="portfolio-row">
                  <span style={{ color: "var(--text-secondary)" }}>{t("wb.unrealizedPnl")}</span>
                  <strong className={pnlClass(portfolio.unrealizedPnl)}>
                    {portfolio.unrealizedPnl != null
                      ? `${formatUsd(portfolio.unrealizedPnl, true)} (${formatPct(portfolio.unrealizedReturnPct, true)})`
                      : t("wb.awaitingQuote")}
                  </strong>
                </div>
                <div className="portfolio-row">
                  <span style={{ color: "var(--text-secondary)" }}>{t("wb.realizedPnl")}</span>
                  <strong className={pnlClass(portfolio.realizedPnl)}>
                    {formatUsd(portfolio.realizedPnl, true)}
                  </strong>
                </div>
                <div
                  className="portfolio-row"
                  style={{ borderTop: "1px solid var(--border)", marginTop: 4, paddingTop: 5 }}
                >
                  <span style={{ fontWeight: 600 }}>{t("wb.totalPnl")}</span>
                  <strong className={pnlClass(portfolio.totalPnl)}>
                    {formatUsd(portfolio.totalPnl, true)}
                    {portfolio.totalReturnPct != null ? ` (${formatPct(portfolio.totalReturnPct, true)})` : ""}
                  </strong>
                </div>
                {portfolio.holdingCount > portfolio.pricedHoldingCount && (
                  <div style={{ fontSize: 10.5, color: "var(--accent-amber)", marginTop: 4 }}>
                    {t("wb.portfolioUnpricedHint")}
                  </div>
                )}
              </div>
            )}
          </div>

          {/* Unified Watchlist Filter Tabs + Quick Search + Collapsible Category Groups */}
          <div className="nav-tabs" style={{ width: "100%", marginTop: 10, marginBottom: 6 }}>
            <button
              type="button"
              className={`nav-tab ${watchlistFilter === "all" ? "active" : ""}`}
              style={{ flex: 1, justifyContent: "center", fontSize: 11, padding: "4px 6px" }}
              onClick={() => setWatchlistFilter("all")}
            >
              {t("wb.wlTabAll", { count: tickers.length })}
            </button>
            <button
              type="button"
              className={`nav-tab ${watchlistFilter === "holding" ? "active" : ""}`}
              style={{ flex: 1, justifyContent: "center", fontSize: 11, padding: "4px 6px" }}
              onClick={() => setWatchlistFilter("holding")}
            >
              {t("wb.wlTabHolding", { count: holdings.length })}
            </button>
            <button
              type="button"
              className={`nav-tab ${watchlistFilter === "watching" ? "active" : ""}`}
              style={{ flex: 1, justifyContent: "center", fontSize: 11, padding: "4px 6px" }}
              onClick={() => setWatchlistFilter("watching")}
            >
              {t("wb.wlTabWatching", { count: watching.length })}
            </button>
          </div>
          <div style={{ display: "flex", gap: 4, alignItems: "center", marginBottom: 6 }}>
            <input
              className="input"
              style={{ height: 27, fontSize: 11.5, flex: 1, minWidth: 0 }}
              placeholder={t("wb.wlSearchPlaceholder")}
              value={watchlistQuery}
              onChange={(e) => setWatchlistQuery(e.target.value)}
            />
            {watchlistQuery && (
              <button
                type="button"
                className="btn btn-ghost btn-sm"
                style={{ height: 27, padding: "0 6px" }}
                onClick={() => setWatchlistQuery("")}
              >
                ×
              </button>
            )}
            <button
              type="button"
              className="btn btn-sm"
              style={{ height: 27, padding: "0 7px", fontSize: 10.5, whiteSpace: "nowrap" }}
              onClick={() => setAddingCategory((v) => !v)}
            >
              {t("wb.newCategoryBtn")}
            </button>
          </div>
          {addingCategory && (
            <form onSubmit={handleCreateCategory} style={{ display: "flex", gap: 4, marginBottom: 6 }}>
              <input
                className="input"
                style={{ height: 26, fontSize: 11.5, flex: 1, minWidth: 0 }}
                placeholder={t("wb.newCategoryPlaceholder")}
                value={newCategoryName}
                onChange={(e) => setNewCategoryName(e.target.value)}
                autoFocus
              />
              <button type="submit" className="btn btn-primary btn-sm" style={{ height: 26, padding: "0 8px" }}>
                {t("wb.createCategory")}
              </button>
            </form>
          )}

          {groupedWatchlist.length === 0 ? (
            <div style={{ fontSize: 11.5, color: "var(--text-muted)", padding: "8px 6px" }}>
              {watchlistFilter === "holding" && !watchlistQuery.trim()
                ? t("wb.noHoldingsYet")
                : t("wb.wlEmptyFilter")}
            </div>
          ) : (
            groupedWatchlist.map((group) => {
              const isCollapsed = !watchlistQuery.trim() && Boolean(collapsedGroups[group.key]);
              return (
                <div key={group.key} style={{ marginBottom: 6 }}>
                  <div
                    className="section-label"
                    style={{
                      padding: "3px 4px",
                      margin: "2px 0",
                      gap: 4,
                    }}
                  >
                    <button
                      type="button"
                      style={{
                        display: "inline-flex",
                        alignItems: "center",
                        gap: 3,
                        minWidth: 0,
                        flex: 1,
                        background: "transparent",
                        border: "none",
                        padding: 0,
                        cursor: "pointer",
                        textAlign: "left",
                        color: "inherit",
                        font: "inherit",
                        letterSpacing: "inherit",
                        textTransform: "inherit",
                      }}
                      onClick={() =>
                        setCollapsedGroups((prev) => ({
                          ...prev,
                          [group.key]: !prev[group.key],
                        }))
                      }
                    >
                      {isCollapsed ? <ChevronRight size={11} /> : <ChevronDown size={11} />}
                      <span style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                        {group.label}
                      </span>
                      <span className="tabular" style={{ marginLeft: 4, opacity: 0.75 }}>{group.items.length}</span>
                    </button>
                    {!group.isUncat && (
                      <div style={{ display: "inline-flex", alignItems: "center", gap: 2, flexShrink: 0 }}>
                        {confirmDeleteCat === group.key ? (
                          <>
                            <button
                              type="button"
                              className="btn btn-danger btn-sm"
                              style={{ height: 18, padding: "0 5px", fontSize: 9.5 }}
                              onClick={() => void handleDeleteCategory(group.key)}
                            >
                              {t("wb.confirmDeleteCategory")}
                            </button>
                            <button
                              type="button"
                              className="btn btn-sm"
                              style={{ height: 18, padding: "0 4px", fontSize: 9.5 }}
                              onClick={() => setConfirmDeleteCat(null)}
                            >
                              ×
                            </button>
                          </>
                        ) : (
                          <>
                            <button
                              type="button"
                              className="btn btn-ghost btn-sm"
                              title={t("wb.addToCategoryTitle", { name: group.label })}
                              style={{ height: 18, padding: "0 4px" }}
                              onClick={() => {
                                nameTouchedRef.current = false;
                                sectorTouchedRef.current = false;
                                setLookupHint(null);
                                setNewCategory(group.key);
                                setNewCollectNews(true);
                                setAddModalOpen(true);
                              }}
                            >
                              <Plus size={10} />
                            </button>
                            <button
                              type="button"
                              className="btn btn-ghost btn-sm"
                              title={t("wb.deleteCategoryTitle")}
                              style={{ height: 18, padding: "0 4px", color: "var(--text-muted)" }}
                              onClick={() => setConfirmDeleteCat(group.key)}
                            >
                              <Trash2 size={10} />
                            </button>
                          </>
                        )}
                      </div>
                    )}
                  </div>
                  {!isCollapsed &&
                    (group.items.length === 0 ? (
                      <div style={{ fontSize: 11, color: "var(--text-muted)", padding: "2px 8px 4px 18px" }}>
                        {t("wb.emptyCategoryHint")}
                      </div>
                    ) : (
                      group.items.map(renderTickerRow)
                    ))}
                </div>
              );
            })
          )}
        </div>

        <div className="macro-mini">
          <div className="section-label" style={{ margin: "0 0 6px" }}>
            <span>{t("wb.upcomingMacro")}</span>
            <button className="btn btn-ghost btn-sm" onClick={onOpenMacroTab}>
              {t("wb.viewAll")} <ArrowUpRight size={11} />
            </button>
          </div>
          {nextMacros.map((m) => {
            const loc = localizeMacro(locale, m);
            return (
              <div
                key={m.macro_id}
                style={{
                  display: "flex",
                  justifyContent: "space-between",
                  fontSize: 11.5,
                  padding: "3px 0",
                  color: "var(--text-secondary)",
                }}
              >
                <span style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap", maxWidth: 165 }}>
                  {loc.shortName}
                </span>
                <span className="tabular" style={{ color: "var(--text-muted)" }}>
                  {m.next_release_at
                    ? formatLocalMonthDay(m.next_release_at)
                    : m.actual_value
                    ? m.unit && !m.actual_value.toLowerCase().endsWith(m.unit.toLowerCase())
                      ? `${m.actual_value}${m.unit}`
                      : m.actual_value
                    : "—"}
                </span>
              </div>
            );
          })}
        </div>
      </aside>

      {/* Center Pane: Signal Stream */}
      {!isChatWide && (
      <section className="pane">
        <div className="pane-header">
          <span className="pane-title">{t("wb.signalsTitle", { count: dedupedSignals.length })}</span>
          {hasActiveFilters && (
            <button className="btn btn-ghost btn-sm" onClick={resetSignalFilters}>
              {t("wb.filterReset")}
            </button>
          )}
        </div>

        <div className="signal-toolbar">
          <div className="multi-select-wrap" ref={tickerMenuRef}>
            <button
              type="button"
              className={`btn btn-sm ${selectedFilterSymbols.length > 0 ? "btn-primary" : ""}`}
              onClick={() => {
                setSourceMenuOpen(false);
                setTickerMenuOpen((v) => !v);
              }}
              aria-haspopup="listbox"
              aria-expanded={tickerMenuOpen}
            >
              <span>{tickerDropdownLabel}</span>
              <ChevronDown size={12} />
            </button>
            {tickerMenuOpen && (
              <div className="multi-select-menu" role="listbox" aria-multiselectable="true">
                <button
                  type="button"
                  className="multi-select-item"
                  onClick={() => setSelectedFilterSymbols([])}
                >
                  <span style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
                    <span style={{ width: 14, display: "inline-flex", justifyContent: "center" }}>
                      {selectedFilterSymbols.length === 0 && <Check size={12} />}
                    </span>
                    <strong style={{ fontWeight: 600 }}>{t("wb.filterAll")}</strong>
                  </span>
                  <span className="tabular" style={{ fontSize: 11, color: "var(--text-muted)" }}>
                    {signals.length}
                  </span>
                </button>
                <div className="multi-select-divider" />
                {tickers.map((tk) => {
                  const checked = selectedFilterSymbols.includes(tk.symbol);
                  return (
                    <button
                      key={tk.symbol}
                      type="button"
                      className="multi-select-item"
                      onClick={() => toggleFilterSymbol(tk.symbol)}
                    >
                      <span style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
                        <input
                          type="checkbox"
                          checked={checked}
                          readOnly
                          style={{ margin: 0, pointerEvents: "none" }}
                        />
                        <span className="ticker-sym" style={{ fontSize: 12 }}>
                          {tk.symbol}
                        </span>
                      </span>
                      <span className="tabular" style={{ fontSize: 11, color: "var(--text-muted)" }}>
                        {signalCountBySymbol[tk.symbol] || 0}
                      </span>
                    </button>
                  );
                })}
              </div>
            )}
          </div>

          {newsSources.length > 0 && (
            <div className="multi-select-wrap" ref={sourceMenuRef}>
              <button
                type="button"
                className="btn btn-sm"
                onClick={() => {
                  setTickerMenuOpen(false);
                  setSourceMenuOpen((v) => !v);
                }}
                aria-haspopup="listbox"
                aria-expanded={sourceMenuOpen}
              >
                <span>{t("wb.sourcesDropdown", { count: enabledNewsSourceCount })}</span>
                <ChevronDown size={12} />
              </button>
              {sourceMenuOpen && (
                <div className="multi-select-menu" style={{ minWidth: 250 }} role="listbox" aria-multiselectable="true">
                  <div style={{ fontSize: 10.5, color: "var(--text-muted)", padding: "4px 8px" }}>
                    {t("wb.sourcesMenuHint")}
                  </div>
                  <div className="multi-select-divider" />
                  {newsSources.map((src) => {
                    const srcName = localizeSourceName(locale, src.source_id, src.name);
                    return (
                      <button
                        key={src.source_id}
                        type="button"
                        className="multi-select-item"
                        onClick={() => handleToggleNewsSource(src)}
                      >
                        <span style={{ display: "inline-flex", alignItems: "center", gap: 6, minWidth: 0 }}>
                          <input
                            type="checkbox"
                            checked={src.enabled}
                            readOnly
                            style={{ margin: 0, pointerEvents: "none", flexShrink: 0 }}
                          />
                          <span
                            style={{
                              fontSize: 11.8,
                              overflow: "hidden",
                              textOverflow: "ellipsis",
                              whiteSpace: "nowrap",
                            }}
                          >
                            {srcName}
                          </span>
                        </span>
                      </button>
                    );
                  })}
                  <div className="multi-select-divider" />
                  <div style={{ display: "flex", gap: 6, padding: "4px 6px" }}>
                    {onScanNow && (
                      <button
                        type="button"
                        className="btn btn-primary btn-sm"
                        style={{ flex: 1 }}
                        disabled={scanning}
                        onClick={() => {
                          setSourceMenuOpen(false);
                          void onScanNow();
                        }}
                      >
                        <RefreshCw size={11} /> {t("wb.sourcesFetchNow")}
                      </button>
                    )}
                    {onOpenSourceSettings && (
                      <button
                        type="button"
                        className="btn btn-sm"
                        style={{ flex: 1 }}
                        onClick={() => {
                          setSourceMenuOpen(false);
                          onOpenSourceSettings();
                        }}
                      >
                        {t("wb.sourcesManage")}
                      </button>
                    )}
                  </div>
                </div>
              )}
            </div>
          )}

          <button
            type="button"
            className={`filter-chip ${highImpactOnly ? "active amber" : ""}`}
            onClick={() => setHighImpactOnly((v) => !v)}
          >
            {t("wb.tagHighImpact")}
          </button>
          <button
            type="button"
            className={`filter-chip ${collisionOnly ? "active red" : ""}`}
            onClick={() => setCollisionOnly((v) => !v)}
          >
            {t("wb.tagCollision")}
          </button>
          <button
            type="button"
            className={`filter-chip ${directionFilter === "bullish" ? "active green" : ""}`}
            onClick={() => setDirectionFilter((cur) => (cur === "bullish" ? null : "bullish"))}
          >
            {t("wb.tagBullish")}
          </button>
          <button
            type="button"
            className={`filter-chip ${directionFilter === "bearish" ? "active red" : ""}`}
            onClick={() => setDirectionFilter((cur) => (cur === "bearish" ? null : "bearish"))}
          >
            {t("wb.tagBearish")}
          </button>
          <button
            type="button"
            className={`filter-chip tabular ${showNoise ? "active" : ""}`}
            onClick={() => setShowNoise((v) => !v)}
          >
            {t("wb.tagNoise", { count: foldedCount })}
          </button>
        </div>

        <div className="pane-scroll">
          {dedupedSignals.length === 0 && (
            <div className="card" style={{ textAlign: "center", color: "var(--text-muted)", padding: 28 }}>
              {t("wb.emptySignals")}
            </div>
          )}

          {displayedSignals.map((sig) => {
            const expanded = expandedSignal === sig.signal_id;
            const stratName = strategyDisplayName(sig.strategy_id);
            const srcBadge = sourceShortLabel(sig.source_id);
            const safeOriginalUrl =
              sig.event_url && /^https?:\/\//i.test(sig.event_url.trim())
                ? sig.event_url.trim()
                : null;
            return (
              <article key={sig.signal_id} className={`signal-card ${sig.thesis_collision ? "collision" : ""}`}>
                <div className="signal-head">
                  <div style={{ display: "flex", alignItems: "center", gap: 5, flexWrap: "wrap" }}>
                    {sig.relatedSymbols.map((sym) => (
                      <span key={sym} className="pill" style={{ fontWeight: 650, color: "var(--text-primary)" }}>
                        {sym}
                      </span>
                    ))}
                    <span
                      className={`pill tabular ${
                        sig.impact_score >= 8 ? "amber" : sig.impact_score <= 3 ? "" : "green"
                      }`}
                    >
                      {t("wb.impactBadge", { score: sig.impact_score })}
                    </span>
                    <span
                      className={`pill ${
                        sig.direction === "bullish"
                          ? "green"
                          : sig.direction === "bearish"
                          ? "red"
                          : sig.direction === "mixed"
                          ? "amber"
                          : ""
                      }`}
                    >
                      {t(`wb.dir.${sig.direction}`)}
                    </span>
                    {sig.thesis_collision && (
                      <span className="pill red">
                        <AlertTriangle size={11} /> {t("wb.thesisCollision")}
                      </span>
                    )}
                    {sig.pushed && <span className="pill green">{t("wb.pushed")}</span>}
                    {srcBadge && <span className="pill">{srcBadge}</span>}
                    {sig.duplicateCount > 1 && (
                      <span
                        className="pill tabular"
                        title={t("wb.mergedDuplicatesTitle", { count: sig.duplicateCount })}
                      >
                        +{sig.duplicateCount - 1}
                      </span>
                    )}
                  </div>
                  <span className="tabular" style={{ fontSize: 11, color: "var(--text-muted)" }}>
                    {formatLocalDateTime(sig.created_at)}
                  </span>
                </div>

                <h3
                  className="signal-title"
                  style={{ cursor: "pointer" }}
                  onClick={() => setExpandedSignal(expanded ? null : sig.signal_id)}
                >
                  {sig.event_title || sig.summary}
                </h3>
                <p className={`signal-summary ${expanded ? "" : "clamped"}`}>{sig.summary}</p>

                <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8 }}>
                  <span style={{ fontSize: 11, color: "var(--text-muted)" }}>
                    {t("wb.lensLabel", { name: stratName })}
                  </span>
                  <div style={{ display: "flex", alignItems: "center", gap: 4 }}>
                    <button
                      type="button"
                      className="btn btn-ghost btn-sm"
                      disabled={Boolean(analyzingEventIds[sig.event_id])}
                      onClick={() => void onAnalyzeSignal?.(sig)}
                    >
                      <Sparkles size={12} />
                      {analyzingEventIds[sig.event_id] ? t("wb.analyzing") : t("wb.aiAnalyze")}
                    </button>
                    {safeOriginalUrl && (
                      <a
                        href={safeOriginalUrl}
                        target="_blank"
                        rel="noopener noreferrer"
                        className="btn btn-ghost btn-sm"
                        style={{ textDecoration: "none" }}
                        title={safeOriginalUrl}
                      >
                        <ArrowUpRight size={13} />
                        {t("wb.openOriginal")}
                      </a>
                    )}
                    <button
                      className="btn btn-ghost btn-sm"
                      onClick={() => setExpandedSignal(expanded ? null : sig.signal_id)}
                    >
                      {expanded ? <ChevronUp size={13} /> : <ChevronDown size={13} />}
                      {expanded ? t("wb.collapseAnalysis") : t("wb.expandAnalysis")}
                    </button>
                  </div>
                </div>

                {expanded && (
                  <div style={{ marginTop: 8 }}>
                    {sig.transmission_path && (
                      <div style={{ fontSize: 11.5, color: "var(--text-secondary)", marginBottom: 8 }}>
                        {t("wb.transmission", { path: sig.transmission_path })}
                      </div>
                    )}
                    <div className="signal-md" style={{ marginTop: 0 }}>
                      <MarkdownBody text={sig.analysis_md} />
                      {sig.valuation && sig.valuation.fair_value != null && (
                        <div style={{ marginTop: 8, paddingTop: 8, borderTop: "1px dashed var(--border)", fontSize: 11.5 }} className="tabular">
                          {t("wb.valSnapshot", {
                            label: localizeValuationLabel(locale, sig.valuation.label),
                            fair: sig.valuation.fair_value.toFixed(2),
                            price: sig.valuation.current_price?.toFixed(2) ?? "—",
                            mos: sig.valuation.margin_of_safety_pct?.toFixed(1) ?? "—",
                          })}
                        </div>
                      )}
                    </div>
                  </div>
                )}
              </article>
            );
          })}

          {remainingSignals > 0 && (
            <div style={{ display: "flex", justifyContent: "center", padding: "6px 0 12px" }}>
              <button
                className="btn btn-sm tabular"
                onClick={() => setVisibleLimit((n) => n + 15)}
              >
                {t("wb.loadMoreSignals", { count: remainingSignals })}
              </button>
            </div>
          )}
        </div>
      </section>
      )}

      {/* Right Pane: Pinned Position & P&L + 3 Clean Sub-Tabs (AI Chat / Overview & Valuation / Triggers) */}
      <aside className="pane">
        {current && (
          <>
            <div
              className="pane-header"
              style={{ flexDirection: "column", alignItems: "stretch", gap: 8 }}
            >
              <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8 }}>
                <div style={{ display: "flex", alignItems: "baseline", gap: 6, minWidth: 0, overflow: "hidden" }}>
                  <span style={{ fontSize: 15, fontWeight: 700, flexShrink: 0 }}>{current.symbol}</span>
                  <span
                    style={{
                      fontSize: 12,
                      color: "var(--text-secondary)",
                      overflow: "hidden",
                      textOverflow: "ellipsis",
                      whiteSpace: "nowrap",
                    }}
                  >
                    {localizeSector(locale, current.sector)}
                  </span>
                </div>
                <div style={{ display: "flex", alignItems: "center", gap: 6, flexShrink: 0 }}>
                  <button
                    className="btn btn-sm"
                    disabled={refreshingQuote}
                    onClick={handleRefreshQuotes}
                    style={{ whiteSpace: "nowrap" }}
                  >
                    <RefreshCw size={11} /> {refreshingQuote ? t("wb.refreshingQuote") : t("wb.refreshQuote")}
                  </button>
                  {confirmDeleteSym === current.symbol ? (
                    <>
                      <button className="btn btn-danger btn-sm" onClick={handleDeleteCurrentTicker}>
                        {t("wb.confirmDeleteTicker")}
                      </button>
                      <button className="btn btn-sm" onClick={() => setConfirmDeleteSym(null)}>
                        {t("wb.cancel")}
                      </button>
                    </>
                  ) : (
                    <button
                      className="btn btn-ghost btn-sm"
                      title={t("wb.deleteTickerTitle", { symbol: current.symbol })}
                      onClick={() => setConfirmDeleteSym(current.symbol)}
                    >
                      <Trash2 size={12} />
                    </button>
                  )}
                </div>
              </div>
              <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                <select
                  className="select"
                  aria-label={t("wb.categoryFieldLabel")}
                  value={current.category || ""}
                  onChange={(e) => void handleAssignCategory(current.symbol, e.target.value)}
                  style={{ height: 24, fontSize: 11, padding: "0 22px 0 8px", width: "auto", maxWidth: 140 }}
                >
                  <option value="">{t("wb.uncategorized")}</option>
                  {categories.map((cat) => (
                    <option key={cat} value={cat}>{cat}</option>
                  ))}
                </select>
                <button
                  type="button"
                  className="btn btn-sm"
                  title={t("wb.newsToggleTitle", { symbol: current.symbol })}
                  onClick={() => void handleToggleNews(current.symbol, current.news_enabled === false)}
                  style={{
                    height: 24,
                    padding: "0 8px",
                    fontSize: 11,
                    whiteSpace: "nowrap",
                    color: current.news_enabled === false ? "var(--text-muted)" : "var(--text-secondary)",
                  }}
                >
                  {current.news_enabled === false ? <BellOff size={10} /> : <Bell size={10} />}
                  {current.news_enabled === false ? t("wb.newsOff") : t("wb.newsOn")}
                </button>
                {current.valuation?.margin_of_safety_pct != null && (
                  <button
                    type="button"
                    className={`pill tabular ${
                      current.valuation.zone === "undervalued"
                        ? "green"
                        : current.valuation.zone === "overvalued"
                        ? "red"
                        : ""
                    }`}
                    style={{ cursor: "pointer", border: "none", height: 24, fontSize: 11 }}
                    onClick={() => setRightTab("overview")}
                  >
                    MoS {current.valuation.margin_of_safety_pct > 0 ? "+" : ""}
                    {current.valuation.margin_of_safety_pct.toFixed(1)}% · {zoneLabel(current.valuation.zone)}
                  </button>
                )}
              </div>
            </div>

            <div className="pane-scroll" style={rightTab === "chat" ? { display: "flex", flexDirection: "column" } : undefined}>
              {/* Dedicated Individual Position & P&L Card (Always Visible at Top) */}
              <div className="card">
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 8 }}>
                  <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
                    <span style={{ fontSize: 12, fontWeight: 650, color: "var(--text-primary)" }}>
                      {t("wb.positionCardTitle")}
                    </span>
                    {(current.shares ?? 0) > 0 ? (
                      <span className="pill green tabular">
                        {t("wb.holdingWeightBadge", {
                          weight:
                            current.position_stats?.weight_pct != null
                              ? `${current.position_stats.weight_pct.toFixed(1)}%`
                              : "—",
                        })}
                      </span>
                    ) : (
                      <span className="pill">{t("wb.watchingBadge")}</span>
                    )}
                  </div>
                  <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
                    {tradeMode ? (
                      <button className="btn btn-sm" onClick={() => setTradeMode(null)}>
                        {t("wb.cancel")}
                      </button>
                    ) : (
                      <>
                        <button className="btn btn-sm btn-primary" onClick={() => openTrade("buy")}>
                          {t("wb.buyBtn")}
                        </button>
                        {(current.shares ?? 0) > 0 && (
                          <button className="btn btn-sm" onClick={() => openTrade("sell")}>
                            {t("wb.sellBtn")}
                          </button>
                        )}
                      </>
                    )}
                  </div>
                </div>

                {tradeMode ? (
                  <div>
                    <div style={{ fontSize: 11.5, fontWeight: 600, color: "var(--text-secondary)", marginBottom: 6 }}>
                      {tradeMode === "buy" ? t("wb.logBuyTitle") : t("wb.logSellTitle")}
                    </div>
                    <div className="grid-2" style={{ gap: 8, marginBottom: 6 }}>
                      <div>
                        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                          <label className="field-label" style={{ marginBottom: 2 }}>{t("wb.tradeSharesLabel")}</label>
                          {tradeMode === "sell" && (current.shares ?? 0) > 0 && (
                            <button
                              type="button"
                              className="btn btn-ghost btn-sm"
                              style={{ height: 18, padding: "0 4px", fontSize: 10.5 }}
                              onClick={() => setTradeShares(formatShares(current.shares))}
                            >
                              {t("wb.sellAllBtn")}
                            </button>
                          )}
                        </div>
                        <input
                          className="input tabular"
                          inputMode="decimal"
                          value={tradeShares}
                          onChange={(e) => setTradeShares(e.target.value)}
                          placeholder="e.g. 10"
                          onKeyDown={(e) => {
                            if (e.key === "Enter") void submitTrade();
                          }}
                        />
                      </div>
                      <div>
                        <label className="field-label" style={{ marginBottom: 2 }}>{t("wb.tradePriceLabel")}</label>
                        <input
                          className="input tabular"
                          inputMode="decimal"
                          value={tradePrice}
                          onChange={(e) => setTradePrice(e.target.value)}
                          placeholder="e.g. 140.00"
                          onKeyDown={(e) => {
                            if (e.key === "Enter") void submitTrade();
                          }}
                        />
                      </div>
                    </div>
                    <div style={{ marginBottom: 6 }}>
                      <input
                        className="input"
                        value={tradeNote}
                        onChange={(e) => setTradeNote(e.target.value)}
                        placeholder={t("wb.tradeNotePlaceholder")}
                        onKeyDown={(e) => {
                          if (e.key === "Enter") void submitTrade();
                        }}
                      />
                    </div>
                    {tradePreview && (
                      <div
                        className={`tabular ${
                          tradePreview.kind === "oversell"
                            ? "pnl-neg"
                            : tradePreview.kind === "sell"
                            ? pnlClass(tradePreview.estRealized)
                            : ""
                        }`}
                        style={{ fontSize: 11, color: tradePreview.kind === "buy" ? "var(--text-secondary)" : undefined, marginBottom: 8 }}
                      >
                        {tradePreview.kind === "buy"
                          ? t("wb.buyPreview", {
                              shares: formatShares(tradePreview.nextSh),
                              cost: formatUsd(tradePreview.nextCost),
                            })
                          : tradePreview.kind === "oversell"
                          ? t("wb.errSellExceedsHolding", {
                              shares: formatShares(tradePreview.sh),
                              held: formatShares(tradePreview.held),
                            })
                          : t("wb.sellPreview", {
                              pnl: formatUsd(tradePreview.estRealized, true),
                              shares: formatShares(tradePreview.remSh),
                            })}
                      </div>
                    )}
                    <button
                      className={`btn btn-sm ${tradeMode === "buy" ? "btn-primary" : "btn-danger"}`}
                      style={{ width: "100%" }}
                      disabled={tradeBusy || tradePreview?.kind === "oversell"}
                      onClick={() => void submitTrade()}
                    >
                      {tradeMode === "buy" ? t("wb.confirmBuy") : t("wb.confirmSell")}
                    </button>
                  </div>
                ) : (current.shares ?? 0) > 0 ? (
                  <div className="tabular">
                    <div className="grid-3" style={{ marginBottom: 8 }}>
                      <div>
                        <div style={{ fontSize: 10.5, color: "var(--text-muted)" }}>{t("wb.posSharesLabel")}</div>
                        <div style={{ fontSize: 14.5, fontWeight: 650 }}>{formatShares(current.shares)}</div>
                      </div>
                      <div>
                        <div style={{ fontSize: 10.5, color: "var(--text-muted)" }}>{t("wb.posCostLabel")}</div>
                        <div style={{ fontSize: 14.5, fontWeight: 650 }}>{formatUsd(current.cost_basis)}</div>
                      </div>
                      <div>
                        <div style={{ fontSize: 10.5, color: "var(--text-muted)" }}>
                          {current.position_stats?.market_value != null
                            ? t("wb.posMarketValue")
                            : t("wb.posCostValue")}
                        </div>
                        <div style={{ fontSize: 14.5, fontWeight: 650 }}>
                          {formatUsd(current.position_stats?.market_value ?? current.position_stats?.cost_value)}
                        </div>
                      </div>
                    </div>
                    <div
                      className="grid-3"
                      style={{ borderTop: "1px dashed var(--border)", paddingTop: 8 }}
                    >
                      <div>
                        <div style={{ fontSize: 10.5, color: "var(--text-muted)" }}>{t("wb.unrealizedPnl")}</div>
                        <div style={{ fontSize: 13, fontWeight: 650 }} className={pnlClass(current.position_stats?.unrealized_pnl)}>
                          {current.position_stats?.unrealized_pnl != null
                            ? formatUsd(current.position_stats.unrealized_pnl, true)
                            : "—"}
                        </div>
                        <div style={{ fontSize: 11 }} className={pnlClass(current.position_stats?.return_pct)}>
                          {current.position_stats?.return_pct != null
                            ? formatPct(current.position_stats.return_pct, true)
                            : t("wb.awaitingQuote")}
                        </div>
                      </div>
                      <div>
                        <div style={{ fontSize: 10.5, color: "var(--text-muted)" }}>{t("wb.realizedPnl")}</div>
                        <div style={{ fontSize: 13, fontWeight: 650 }} className={pnlClass(current.realized_pnl)}>
                          {formatUsd(current.realized_pnl, true)}
                        </div>
                      </div>
                      <div>
                        <div style={{ fontSize: 10.5, color: "var(--text-muted)" }}>{t("wb.totalPnl")}</div>
                        <div
                          style={{ fontSize: 13, fontWeight: 650 }}
                          className={pnlClass(current.position_stats?.total_pnl ?? current.realized_pnl)}
                        >
                          {formatUsd(current.position_stats?.total_pnl ?? current.realized_pnl, true)}
                        </div>
                      </div>
                    </div>
                  </div>
                ) : (
                  <div style={{ fontSize: 11.8, color: "var(--text-secondary)" }}>
                    {current.realized_pnl !== 0 ? (
                      <div className="portfolio-row tabular">
                        <span>{t("wb.closedRealizedLabel")}</span>
                        <strong className={pnlClass(current.realized_pnl)}>
                          {formatUsd(current.realized_pnl, true)}
                        </strong>
                      </div>
                    ) : (
                      t("wb.positionEmptyHint")
                    )}
                  </div>
                )}

                {tickerActions.length > 0 && (
                  <div style={{ marginTop: 10, paddingTop: 8, borderTop: "1px dashed var(--border)" }}>
                    <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 4 }}>
                      <span style={{ fontSize: 10.5, fontWeight: 600, color: "var(--text-muted)" }}>
                        {t("wb.tradeHistoryTitle", { count: tickerActions.length })}
                      </span>
                      {tickerActions.length > 3 && (
                        <button
                          type="button"
                          className="btn btn-ghost btn-sm"
                          style={{ height: 18, padding: "0 4px", fontSize: 10.5 }}
                          onClick={() => setShowAllActions((v) => !v)}
                        >
                          {showAllActions
                            ? t("wb.collapseHistory")
                            : t("wb.showAllHistory", { count: tickerActions.length })}
                        </button>
                      )}
                    </div>
                    <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
                      {(showAllActions ? tickerActions : tickerActions.slice(0, 3)).map((a) => (
                        <div
                          key={a.action_id}
                          style={{
                            display: "flex",
                            justifyContent: "space-between",
                            alignItems: "center",
                            fontSize: 11,
                            gap: 6,
                          }}
                        >
                          <div style={{ display: "flex", alignItems: "center", gap: 5, minWidth: 0 }}>
                            <span
                              className={`pill ${a.action_type === "buy" || a.action_type === "add" ? "green" : "amber"}`}
                              style={{ fontSize: 9.5, padding: "1px 5px", textTransform: "uppercase" }}
                            >
                              {a.action_type}
                            </span>
                            <span className="tabular" style={{ whiteSpace: "nowrap" }}>
                              {formatShares(a.shares)} @ ${a.price.toFixed(2)}
                            </span>
                            <span className="tabular" style={{ color: "var(--text-muted)", fontSize: 10.5 }}>
                              {formatLocalMonthDay(a.executed_at)}
                            </span>
                          </div>
                          {confirmUndoActionId === a.action_id ? (
                            <div style={{ display: "flex", gap: 4, flexShrink: 0 }}>
                              <button
                                className="btn btn-danger btn-sm"
                                style={{ height: 20, padding: "0 6px", fontSize: 10 }}
                                onClick={() => void handleUndoAction(a.action_id, current.symbol)}
                              >
                                {t("wb.confirmUndoAction")}
                              </button>
                              <button
                                className="btn btn-sm"
                                style={{ height: 20, padding: "0 5px", fontSize: 10 }}
                                onClick={() => setConfirmUndoActionId(null)}
                              >
                                {t("wb.cancel")}
                              </button>
                            </div>
                          ) : (
                            <button
                              className="btn btn-ghost btn-sm"
                              style={{ height: 20, padding: "0 5px", fontSize: 10, color: "var(--text-muted)" }}
                              onClick={() => setConfirmUndoActionId(a.action_id)}
                            >
                              {t("wb.undoAction")}
                            </button>
                          )}
                        </div>
                      ))}
                    </div>
                  </div>
                )}
              </div>

              {/* Right Pane Sub-Tabs: Keep Each Workspace Clean & Focused */}
              <div className="nav-tabs" style={{ width: "100%", marginBottom: 10 }}>
                <button
                  className={`nav-tab ${rightTab === "chat" ? "active" : ""}`}
                  style={{ flex: 1, justifyContent: "center" }}
                  onClick={() => setRightTab("chat")}
                >
                  <Sparkles size={12} /> {t("wb.rtab.chat")}
                </button>
                <button
                  className={`nav-tab ${rightTab === "overview" ? "active" : ""}`}
                  style={{ flex: 1, justifyContent: "center" }}
                  onClick={() => setRightTab("overview")}
                >
                  {t("wb.rtab.overview")}
                </button>
                <button
                  className={`nav-tab ${rightTab === "triggers" ? "active" : ""}`}
                  style={{ flex: 1, justifyContent: "center" }}
                  onClick={() => setRightTab("triggers")}
                >
                  {t("wb.rtab.triggers", { count: triggers.length })}
                </button>
              </div>

              {/* Sub-Tab 1: AI Chat (One Ticker = One Persistent Session) */}
              {rightTab === "chat" && (() => {
                const visibleMessages =
                  liveUserMsg && !chatMessages.some((m) => m.msg_id === liveUserMsg.msg_id)
                    ? [...chatMessages, liveUserMsg]
                    : chatMessages;
                const activeChatStrat = chatStrategyId;
                const isStreaming = chatBusy || approvalBusy;
                const hasLiveTrace = streamingThinking.trim().length > 0 || streamingSteps.length > 0;
                const renderTraceSteps = (steps: ChatTraceStep[]) =>
                  steps.map((st) => (
                    <div key={st.id} style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 6 }}>
                      <span style={{ display: "inline-flex", alignItems: "center", gap: 4, minWidth: 0 }}>
                        <Wrench size={10} />
                        <code style={{ fontSize: 10.5 }}>{st.tool_name}</code>
                        {st.query && <span style={{ color: "var(--text-muted)" }}>("{st.query}")</span>}
                      </span>
                      <span className="tabular" style={{ fontSize: 10, color: st.status === "error" || st.status === "rejected" ? "var(--accent-crimson)" : "var(--text-muted)", flexShrink: 0 }}>
                        {st.status === "running"
                          ? "..."
                          : st.status === "rejected"
                          ? "rejected"
                          : st.duration_ms != null
                          ? `${st.duration_ms}ms`
                          : st.status}
                      </span>
                    </div>
                  ));

                return (
                  <div
                    className="card"
                    style={{
                      maxWidth: isChatWide ? 820 : undefined,
                      width: isChatWide ? "100%" : undefined,
                      margin: isChatWide ? "0 auto" : 0,
                      flex: 1,
                      minHeight: 320,
                      display: "flex",
                      flexDirection: "column",
                    }}
                  >
                    <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8, flexWrap: "nowrap", marginBottom: 6 }}>
                      <div
                        style={{
                          fontSize: 11.5,
                          fontWeight: 600,
                          color: "var(--text-secondary)",
                          display: "flex",
                          alignItems: "center",
                          gap: 5,
                          minWidth: 0,
                          whiteSpace: "nowrap",
                          overflow: "hidden",
                          textOverflow: "ellipsis",
                        }}
                      >
                        <Sparkles size={12} style={{ flexShrink: 0 }} /> {t("wb.chatTitle", { symbol: current.symbol })}
                      </div>
                      <div style={{ display: "flex", alignItems: "center", gap: 2, flexShrink: 0 }}>
                        {chatMessages.length > 0 && (
                          confirmClearChat ? (
                            <>
                              <button
                                type="button"
                                className="btn btn-danger btn-sm"
                                style={{ height: 24, padding: "0 7px", fontSize: 11 }}
                                onClick={() => void handleClearChat()}
                              >
                                {t("wb.chatClearConfirm")}
                              </button>
                              <button
                                type="button"
                                className="btn btn-sm"
                                style={{ height: 24, padding: "0 6px", fontSize: 11 }}
                                onClick={() => setConfirmClearChat(false)}
                              >
                                {t("wb.cancel")}
                              </button>
                            </>
                          ) : (
                            <button
                              type="button"
                              className="btn btn-ghost btn-sm"
                              style={{ width: 24, height: 24, padding: 0, justifyContent: "center" }}
                              title={t("wb.chatClear")}
                              aria-label={t("wb.chatClear")}
                              onClick={() => setConfirmClearChat(true)}
                            >
                              <Trash2 size={12} />
                            </button>
                          )
                        )}
                        <button
                          type="button"
                          className="btn btn-ghost btn-sm"
                          style={{ width: 24, height: 24, padding: 0, justifyContent: "center" }}
                          onClick={() => setChatExpanded((v) => !v)}
                          title={chatExpanded ? t("wb.chatCollapse") : t("wb.chatExpand")}
                          aria-label={chatExpanded ? t("wb.chatCollapse") : t("wb.chatExpand")}
                        >
                          {chatExpanded ? <Minimize2 size={13} /> : <Maximize2 size={13} />}
                        </button>
                      </div>
                    </div>

                    <div className="chat-box" ref={chatBoxRef}>
                      {visibleMessages.length === 0 && !isStreaming && (
                        <div style={{ display: "flex", flexDirection: "column", gap: 6, padding: "6px 0" }}>
                          <div style={{ fontSize: 11.8, color: "var(--text-muted)" }}>
                            {t("wb.chatEmptyHint", { symbol: current.symbol })}
                          </div>
                          <button
                            type="button"
                            className="chat-starter-chip"
                            onClick={() => void sendChatMessage(t("wb.chatStarter1"))}
                          >
                            {t("wb.chatStarter1")}
                          </button>
                          <button
                            type="button"
                            className="chat-starter-chip"
                            onClick={() => void sendChatMessage(t("wb.chatStarter2"))}
                          >
                            {t("wb.chatStarter2")}
                          </button>
                          <button
                            type="button"
                            className="chat-starter-chip"
                            onClick={() => void sendChatMessage(t("wb.chatStarter3"))}
                          >
                            {t("wb.chatStarter3")}
                          </button>
                        </div>
                      )}

                      {visibleMessages.map((m) => {
                        const trace = m.role === "assistant" ? tracesByMsgId[m.msg_id] : undefined;
                        const traceOpen = Boolean(expandedTraces[m.msg_id]);
                        const traceCount = trace ? trace.steps.length + (trace.thinking.trim() ? 1 : 0) : 0;
                        return (
                          <div key={m.msg_id} className={`chat-bubble ${m.role}`}>
                            {trace && traceCount > 0 && (
                              <div className="chat-trace">
                                <button
                                  type="button"
                                  className="chat-trace-btn"
                                  onClick={() =>
                                    setExpandedTraces((prev) => ({ ...prev, [m.msg_id]: !prev[m.msg_id] }))
                                  }
                                >
                                  <span>{t("wb.chatTraceSummary", { count: traceCount })}</span>
                                  {traceOpen ? <ChevronUp size={12} /> : <ChevronDown size={12} />}
                                </button>
                                {traceOpen && (
                                  <div className="chat-trace-body">
                                    {trace.thinking.trim() && (
                                      <div style={{ whiteSpace: "pre-wrap", color: "var(--text-muted)" }}>
                                        {trace.thinking}
                                      </div>
                                    )}
                                    {renderTraceSteps(trace.steps)}
                                  </div>
                                )}
                              </div>
                            )}
                            {m.role === "assistant" ? <MarkdownBody text={m.content} /> : m.content}
                            {m.role === "assistant" && (
                              <div style={{ marginTop: 7 }}>
                                <button className="btn btn-sm" onClick={() => handleCommitReply(m)}>
                                  {t("wb.commitNote")}
                                </button>
                              </div>
                            )}
                          </div>
                        );
                      })}

                      {isStreaming && !pendingApproval && (
                        <div className="chat-bubble assistant">
                          {hasLiveTrace && (
                            <div className="chat-trace">
                              <button
                                type="button"
                                className="chat-trace-btn"
                                onClick={() =>
                                  setExpandedTraces((prev) => ({ ...prev, __live__: !prev.__live__ }))
                                }
                              >
                                <span>
                                  {t("wb.chatTraceSummary", {
                                    count: streamingSteps.length + (streamingThinking.trim() ? 1 : 0),
                                  })}
                                </span>
                                {expandedTraces.__live__ ? <ChevronUp size={12} /> : <ChevronDown size={12} />}
                              </button>
                              {expandedTraces.__live__ !== false && (
                                <div className="chat-trace-body">
                                  {streamingThinking.trim() && (
                                    <div style={{ whiteSpace: "pre-wrap", color: "var(--text-muted)" }}>
                                      {streamingThinking}
                                    </div>
                                  )}
                                  {renderTraceSteps(streamingSteps)}
                                </div>
                              )}
                            </div>
                          )}
                          {streamingText ? (
                            <>
                              <MarkdownBody text={streamingText} />
                              <span className="chat-cursor" />
                            </>
                          ) : (
                            <span style={{ color: "var(--text-muted)", fontSize: 12 }}>
                              {t("wb.chatThinking")}
                              <span className="chat-cursor" />
                            </span>
                          )}
                        </div>
                      )}

                      {lastToolEvents.length > 0 && !pendingApproval && !isStreaming && (
                        <div style={{ fontSize: 10.5, color: "var(--text-muted)", padding: "2px 4px" }}>
                          {t("wb.mcpToolsUsed", {
                            tools: lastToolEvents
                              .map((ev) => (ev.kind === "search" ? `search("${ev.query || ""}")` : ev.tool_name))
                              .join(" → "),
                          })}
                        </div>
                      )}

                      {pendingApproval && (
                        <div
                          style={{
                            padding: 10,
                            borderRadius: 8,
                            border: "1px solid #f0d7b1",
                            background: "var(--accent-amber-bg)",
                            fontSize: 11.5,
                          }}
                        >
                          <div style={{ fontWeight: 600, color: "var(--accent-amber)", marginBottom: 4 }}>
                            {t("wb.mcpApprovalTitle")}
                          </div>
                          <div style={{ color: "var(--text-secondary)", marginBottom: 4 }}>
                            {t("wb.mcpApprovalServer", { server: pendingApproval.server_id })} ·{" "}
                            <code>{pendingApproval.tool_name}</code>
                          </div>
                          <pre
                            style={{
                              margin: "0 0 8px",
                              padding: 6,
                              borderRadius: 6,
                              background: "var(--bg-surface)",
                              border: "1px solid var(--border)",
                              fontSize: 11,
                              whiteSpace: "pre-wrap",
                              wordBreak: "break-word",
                            }}
                          >
                            {JSON.stringify(pendingApproval.arguments || {}, null, 2)}
                          </pre>
                          <div style={{ display: "flex", gap: 6 }}>
                            <button
                              className="btn btn-primary btn-sm"
                              disabled={approvalBusy}
                              onClick={() => void handleResolveApproval(true)}
                            >
                              {approvalBusy ? t("wb.mcpRunning") : t("wb.mcpApproveBtn")}
                            </button>
                            <button
                              className="btn btn-sm"
                              disabled={approvalBusy}
                              onClick={() => void handleResolveApproval(false)}
                            >
                              {t("wb.mcpRejectBtn")}
                            </button>
                          </div>
                        </div>
                      )}

                      {chatError && (
                        <div
                          style={{
                            padding: "8px 10px",
                            borderRadius: 8,
                            border: "1px solid #e6bfb9",
                            background: "var(--accent-crimson-bg)",
                            color: "var(--accent-crimson)",
                            fontSize: 11.2,
                            display: "flex",
                            alignItems: "flex-start",
                            justifyContent: "space-between",
                            gap: 8,
                            userSelect: "text",
                          }}
                        >
                          <div style={{ wordBreak: "break-word", whiteSpace: "pre-wrap", minWidth: 0, flex: 1 }}>
                            {chatError}
                          </div>
                          <div style={{ display: "flex", gap: 2, flexShrink: 0 }}>
                            <button
                              type="button"
                              className="btn btn-ghost btn-sm"
                              style={{ width: 22, height: 22, padding: 0, color: "var(--accent-crimson)" }}
                              title="Copy error"
                              onClick={() => {
                                void navigator.clipboard?.writeText(chatError);
                                onToast("Copied");
                              }}
                            >
                              <Copy size={11} />
                            </button>
                            <button
                              type="button"
                              className="btn btn-ghost btn-sm"
                              style={{ width: 22, height: 22, padding: 0, color: "var(--accent-crimson)" }}
                              title={t("wb.cancel")}
                              onClick={() => setChatError(null)}
                            >
                              <X size={11} />
                            </button>
                          </div>
                        </div>
                      )}
                    </div>

                    <form
                      onSubmit={handleSendChat}
                      style={{ marginTop: 8, paddingTop: 8, borderTop: "1px solid var(--border)", flexShrink: 0 }}
                    >
                      <div style={{ display: "flex", gap: 6, alignItems: "flex-end" }}>
                        <textarea
                          className="textarea"
                          style={{ minHeight: 40, maxHeight: 140, height: 40, padding: "9px 10px", fontSize: 12.2, lineHeight: 1.45 }}
                          placeholder={t("wb.chatPlaceholder", { symbol: current.symbol })}
                          value={chatInput}
                          onChange={(e) => setChatInput(e.target.value)}
                          onKeyDown={(e) => {
                            if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
                              e.preventDefault();
                              void sendChatMessage(chatInput);
                            }
                          }}
                        />
                        {isStreaming ? (
                          <button
                            className="btn btn-danger"
                            type="button"
                            style={{ width: 40, height: 40, padding: 0, flexShrink: 0, justifyContent: "center", alignItems: "center" }}
                            onClick={handleStopChat}
                            title={t("wb.chatStop")}
                            aria-label={t("wb.chatStop")}
                          >
                            <Square size={12} fill="currentColor" />
                          </button>
                        ) : (
                          <button
                            className="btn btn-primary"
                            type="submit"
                            style={{ width: 40, height: 40, padding: 0, flexShrink: 0, justifyContent: "center", alignItems: "center" }}
                            disabled={!chatInput.trim()}
                            aria-label="Send"
                          >
                            <Send size={14} />
                          </button>
                        )}
                      </div>
                      <div
                        style={{
                          display: "flex",
                          alignItems: "center",
                          justifyContent: "space-between",
                          gap: 8,
                          marginTop: 5,
                        }}
                      >
                        <div style={{ fontSize: 10.5, color: "var(--text-muted)", minWidth: 0 }}>
                          {t("wb.chatInputHint")}
                        </div>
                        <select
                          className="select"
                          style={{ width: "auto", maxWidth: 180, height: 22, padding: "0 6px", fontSize: 10.8, flexShrink: 0 }}
                          value={activeChatStrat}
                          disabled={isStreaming}
                          onChange={(e) => setChatStrategyId(e.target.value)}
                        >
                          <option value="">{t("wb.chatStrategyNone")}</option>
                          {strategies.map((st) => (
                            <option key={st.id} value={st.id}>
                              {localizeStrategy(locale, st).name}
                            </option>
                          ))}
                        </select>
                      </div>
                    </form>
                  </div>
                );
              })()}

              {/* Sub-Tab 2: Overview, Custom Valuation & Extracted Facts */}
              {rightTab === "overview" && (
                <>
                  <div className="card">
                    <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 6 }}>
                      <span style={{ fontSize: 11.5, fontWeight: 600, color: "var(--text-secondary)" }}>
                        {t("wb.fairValueManualTitle")}
                      </span>
                      {current.valuation?.fair_value != null && current.valuation?.zone && current.valuation.zone !== "unknown" && (
                        <span
                          className={`pill ${
                            current.valuation.zone === "undervalued"
                              ? "green"
                              : current.valuation.zone === "overvalued"
                              ? "red"
                              : ""
                          }`}
                        >
                          {zoneLabel(current.valuation.zone)}
                        </span>
                      )}
                    </div>
                    <div className="grid-3 tabular">
                      <div>
                        <div style={{ fontSize: 11, color: "var(--text-muted)" }}>{t("wb.price")}</div>
                        <div style={{ fontSize: 16, fontWeight: 650 }}>
                          {current.last_price != null ? `$${current.last_price.toFixed(2)}` : "—"}
                        </div>
                      </div>
                      <div>
                        <div style={{ fontSize: 11, color: "var(--text-muted)" }}>{t("wb.fairValue")}</div>
                        <div style={{ fontSize: 16, fontWeight: 650 }}>
                          {current.valuation?.fair_value != null ? `$${current.valuation.fair_value.toFixed(2)}` : "—"}
                        </div>
                      </div>
                      <div>
                        <div style={{ fontSize: 11, color: "var(--text-muted)" }}>{t("wb.marginOfSafety")}</div>
                        <div
                          style={{
                            fontSize: 16,
                            fontWeight: 650,
                            color:
                              (current.valuation?.margin_of_safety_pct ?? 0) >= 15
                                ? "var(--accent-emerald)"
                                : (current.valuation?.margin_of_safety_pct ?? 0) < 0
                                ? "var(--accent-crimson)"
                                : "var(--text-primary)",
                          }}
                        >
                          {current.valuation?.margin_of_safety_pct != null
                            ? `${current.valuation.margin_of_safety_pct.toFixed(1)}%`
                            : "—"}
                        </div>
                      </div>
                    </div>
                    <div
                      style={{
                        display: "flex",
                        alignItems: "center",
                        gap: 6,
                        marginTop: 10,
                        paddingTop: 8,
                        borderTop: "1px solid var(--border-subtle)",
                      }}
                    >
                      <span style={{ fontSize: 11, color: "var(--text-muted)", whiteSpace: "nowrap" }}>
                        {t("wb.targetFairValue")}
                      </span>
                      <input
                        className="input tabular"
                        type="number"
                        step="0.01"
                        min="0"
                        placeholder={t("wb.targetFairValuePlaceholder")}
                        value={draftTargetFv}
                        onChange={(e) => setDraftTargetFv(e.target.value)}
                        onKeyDown={(e) => {
                          if (e.key === "Enter") void saveTargetFairValue();
                        }}
                        style={{ flex: 1, minWidth: 90, height: 26, fontSize: 11.5 }}
                      />
                      <button
                        className="btn btn-sm btn-primary"
                        onClick={() => void saveTargetFairValue()}
                        style={{ height: 26, padding: "0 10px" }}
                      >
                        {t("wb.setTarget")}
                      </button>
                      {current.metrics?.target_fair_value != null && (
                        <button
                          className="btn btn-sm"
                          onClick={() => void clearTargetFairValue()}
                          style={{ height: 26, padding: "0 8px" }}
                        >
                          {t("wb.clearTarget")}
                        </button>
                      )}
                    </div>
                    {(() => {
                      const activeStrat =
                        strategies.find((s) => s.id === current.default_strategy_id) || strategies[0];
                      if (!activeStrat) return null;
                      const valLabel = localizeValuationLabel(locale, activeStrat.valuation?.label) || activeStrat.name;
                      return (
                        <div
                          style={{
                            marginTop: 8,
                            paddingTop: 8,
                            borderTop: "1px dashed var(--border)",
                            fontSize: 11,
                          }}
                        >
                          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 6 }}>
                            <span style={{ color: "var(--text-muted)" }}>
                              {t("wb.calcRowLabel", { label: valLabel })}
                            </span>
                            <button
                              type="button"
                              className="btn btn-sm"
                              disabled={calcBusy}
                              onClick={() => void runValuationCalc()}
                              style={{ height: 24, padding: "0 8px", fontSize: 11 }}
                            >
                              {calcBusy ? t("wb.calculating") : t("wb.calcBtn")}
                            </button>
                          </div>
                          {calcResult && (
                            <div
                              style={{
                                display: "flex",
                                justifyContent: "space-between",
                                alignItems: "center",
                                gap: 6,
                                marginTop: 6,
                              }}
                              className="tabular"
                            >
                              {calcResult.fair_value != null ? (
                                <>
                                  <span style={{ color: "var(--text-secondary)" }}>
                                    {calcResult.margin_of_safety_pct != null
                                      ? t("wb.calcResult", {
                                          fair: calcResult.fair_value.toFixed(2),
                                          mos: calcResult.margin_of_safety_pct.toFixed(1),
                                        })
                                      : t("wb.calcResultNoPrice", {
                                          fair: calcResult.fair_value.toFixed(2),
                                        })}
                                  </span>
                                  <button
                                    type="button"
                                    className="btn btn-sm"
                                    onClick={() => void applyCalculatedFairValue(calcResult.fair_value!)}
                                    style={{ height: 22, padding: "0 8px", fontSize: 10.5 }}
                                  >
                                    {t("wb.applyCalcBtn")}
                                  </button>
                                </>
                              ) : (
                                <span style={{ color: "var(--accent-crimson)" }}>
                                  {calcResult.error || "—"}
                                </span>
                              )}
                            </div>
                          )}
                        </div>
                      );
                    })()}
                  </div>

                  {editingProfile ? (
                    <div className="card">
                      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 8 }}>
                        <strong style={{ fontSize: 12 }}>{t("wb.editProfile")}</strong>
                        <button className="btn btn-sm" onClick={() => setEditingProfile(false)}>{t("wb.cancel")}</button>
                      </div>
                      <div style={{ marginBottom: 8 }}>
                        <label className="field-label">{t("wb.sectorLabel")}</label>
                        <input
                          className="input"
                          value={draftSector}
                          onChange={(e) => setDraftSector(e.target.value)}
                          placeholder={t("wb.sectorPlaceholder")}
                        />
                      </div>
                      <div style={{ marginBottom: 8 }}>
                        <label className="field-label">{t("wb.defaultStrategy")}</label>
                        <select className="select" value={draftStrategy} onChange={(e) => setDraftStrategy(e.target.value)}>
                          {strategies.map((s) => (
                            <option key={s.id} value={s.id}>{localizeStrategy(locale, s).name}</option>
                          ))}
                        </select>
                      </div>
                      <div style={{ marginBottom: 14 }}>
                        <label className="field-label" style={{ marginBottom: 8 }}>{t("wb.metricsSection")}</label>
                        <div className="grid-3" style={{ columnGap: 8, rowGap: 10 }}>
                          <div>
                            <label className="field-label" style={{ fontSize: 10.5, fontWeight: 500, color: "var(--text-muted)", marginBottom: 4 }} title="Earnings Per Share (TTM)">EPS</label>
                            <input
                              className="input tabular"
                              placeholder="e.g. 6.5"
                              value={draftMetrics.eps}
                              onChange={(e) => setDraftMetrics((prev) => ({ ...prev, eps: e.target.value }))}
                            />
                          </div>
                          <div>
                            <label className="field-label" style={{ fontSize: 10.5, fontWeight: 500, color: "var(--text-muted)", marginBottom: 4 }} title="Forward Earnings Per Share (manual estimate)">Fwd EPS</label>
                            <input
                              className="input tabular"
                              placeholder="e.g. 7.8"
                              value={draftMetrics.forward_eps}
                              onChange={(e) => setDraftMetrics((prev) => ({ ...prev, forward_eps: e.target.value }))}
                            />
                          </div>
                          <div>
                            <label className="field-label" style={{ fontSize: 10.5, fontWeight: 500, color: "var(--text-muted)", marginBottom: 4 }} title="Free Cash Flow Per Share (TTM)">FCF/sh</label>
                            <input
                              className="input tabular"
                              placeholder="e.g. 5.2"
                              value={draftMetrics.fcf_per_share}
                              onChange={(e) => setDraftMetrics((prev) => ({ ...prev, fcf_per_share: e.target.value }))}
                            />
                          </div>
                          <div>
                            <label className="field-label" style={{ fontSize: 10.5, fontWeight: 500, color: "var(--text-muted)", marginBottom: 4 }} title="Book Value Per Share">BVPS</label>
                            <input
                              className="input tabular"
                              placeholder="e.g. 12.4"
                              value={draftMetrics.bvps}
                              onChange={(e) => setDraftMetrics((prev) => ({ ...prev, bvps: e.target.value }))}
                            />
                          </div>
                          <div>
                            <label className="field-label" style={{ fontSize: 10.5, fontWeight: 500, color: "var(--text-muted)", marginBottom: 4 }} title="Return on Equity as decimal (e.g. 0.25 = 25%)">ROE (0.25)</label>
                            <input
                              className="input tabular"
                              placeholder="0.25"
                              value={draftMetrics.roe}
                              onChange={(e) => setDraftMetrics((prev) => ({ ...prev, roe: e.target.value }))}
                            />
                          </div>
                        </div>
                      </div>
                      <div style={{ marginBottom: 12 }}>
                        <label className="field-label">{t("wb.thesisLabel")}</label>
                        <textarea className="textarea" value={draftThesis} onChange={(e) => setDraftThesis(e.target.value)} />
                      </div>
                      <div style={{ marginBottom: 12 }}>
                        <label className="field-label">{t("wb.killSwitchLabel")}</label>
                        <textarea className="textarea" value={draftKill} onChange={(e) => setDraftKill(e.target.value)} />
                      </div>
                      <button className="btn btn-primary" style={{ width: "100%" }} onClick={saveProfile}>
                        {t("wb.saveProfile")}
                      </button>
                    </div>
                  ) : (
                    <div className="card">
                      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 6 }}>
                        <span style={{ fontSize: 11.5, fontWeight: 600, color: "var(--text-secondary)" }}>
                          {t("wb.thesisLabel")}
                        </span>
                        <button className="btn btn-sm" onClick={openEdit}>{t("wb.editProfile")}</button>
                      </div>
                      <div style={{ fontSize: 12.2, marginBottom: 8 }}>{current.thesis || t("wb.notFilled")}</div>
                      <div style={{ fontSize: 11, fontWeight: 600, color: "var(--accent-crimson)", marginBottom: 3 }}>{t("wb.killSwitchLabel")}</div>
                      <div style={{ fontSize: 12.2 }}>{current.kill_switch || t("wb.notFilled")}</div>
                      {current.links.length > 0 && (
                        <div style={{ marginTop: 8, display: "flex", gap: 4, flexWrap: "wrap" }}>
                          {current.links.map((lnk) => (
                            <span key={lnk.id || lnk.target_entity} className="pill" title={lnk.direction_note}>
                              {lnk.relation_type}: {lnk.target_entity}
                            </span>
                          ))}
                        </div>
                      )}
                    </div>
                  )}

                  <div className="card">
                    <div style={{ fontSize: 11.5, fontWeight: 600, color: "var(--text-secondary)", marginBottom: 6 }}>
                      {t("wb.factsTitle", { count: facts.length })}
                    </div>
                    {facts.length === 0 ? (
                      <div style={{ fontSize: 11.5, color: "var(--text-muted)" }}>{t("wb.factsEmpty")}</div>
                    ) : (
                      facts.slice(0, 6).map((f) => (
                        <div key={f.fact_id} style={{ fontSize: 11.5, padding: "4px 0", borderBottom: "1px dashed var(--border)" }}>
                          <div style={{ display: "flex", justifyContent: "space-between" }}>
                            <strong>{f.label}</strong>
                            <span className="tabular" style={{ color: "var(--text-muted)" }}>{formatLocalMonthDay(f.observed_at)}</span>
                          </div>
                          <div style={{ color: "var(--text-secondary)" }}>{f.value_text}</div>
                        </div>
                      ))
                    )}
                  </div>
                </>
              )}

              {/* Sub-Tab 3: Price & Valuation Triggers */}
              {rightTab === "triggers" && (
                <div className="card">
                  <div style={{ fontSize: 11.5, fontWeight: 600, color: "var(--text-secondary)", marginBottom: 6 }}>
                    {t("wb.triggersTitle")}
                  </div>
                  {triggers.map((trg) => (
                    <div
                      key={trg.trigger_id}
                      style={{
                        display: "flex",
                        justifyContent: "space-between",
                        alignItems: "center",
                        fontSize: 11.5,
                        padding: "4px 0",
                        borderBottom: "1px dashed var(--border)",
                      }}
                    >
                      <span className="tabular">
                        {ruleLabel(trg.rule_type)} <strong>{trg.threshold}</strong>
                      </span>
                      <button
                        className="btn btn-ghost btn-sm"
                        onClick={async () => {
                          try {
                            await api.deleteTrigger(trg.trigger_id);
                            await refreshTicker();
                            onToast(t("wb.toastTriggerDeleted"));
                          } catch (err) {
                            onToast(t("wb.toastTriggerDeleteFailed", { err: String(err) }));
                          }
                        }}
                      >
                        <Trash2 size={11} />
                      </button>
                    </div>
                  ))}
                  <div style={{ display: "flex", gap: 6, marginTop: 8 }}>
                    <select className="select" style={{ flex: 1.4, fontSize: 11.5 }} value={newRule} onChange={(e) => setNewRule(e.target.value as PriceTrigger["rule_type"])}>
                      {RULE_TYPES.map((k) => (
                        <option key={k} value={k}>{ruleLabel(k)}</option>
                      ))}
                    </select>
                    <input className="input tabular" style={{ flex: 0.7 }} value={newThreshold} onChange={(e) => setNewThreshold(e.target.value)} />
                    <button className="btn btn-sm" onClick={handleAddTrigger}>{t("wb.add")}</button>
                  </div>
                </div>
              )}
            </div>
          </>
        )}
      </aside>

      {/* Add Ticker Modal */}
      {addModalOpen && (
        <div className="modal-backdrop" onClick={() => setAddModalOpen(false)}>
          <form className="modal-card" onClick={(e) => e.stopPropagation()} onSubmit={handleAddTicker}>
            <h3 style={{ margin: "0 0 12px" }}>{t("wb.addModalTitle")}</h3>
            <div className="grid-2" style={{ marginBottom: 10 }}>
              <div>
                <label className="field-label">{t("wb.symbolLabel")}</label>
                <input
                  className="input"
                  value={newSym}
                  onChange={(e) => {
                    const next = e.target.value;
                    setNewSym(next);
                    if (!nameTouchedRef.current) setNewName("");
                    if (!sectorTouchedRef.current) setNewSector("");
                  }}
                  placeholder={t("wb.symbolPlaceholder")}
                  required
                  autoFocus
                />
              </div>
              <div>
                <label className="field-label">{t("wb.companyLabel")}</label>
                <input
                  className="input"
                  value={newName}
                  onChange={(e) => {
                    nameTouchedRef.current = Boolean(e.target.value.trim());
                    setNewName(e.target.value);
                  }}
                  placeholder={t("wb.optionalAutoPlaceholder")}
                />
              </div>
            </div>
            <div className="grid-2" style={{ marginBottom: lookupHint ? 6 : 12 }}>
              <div>
                <label className="field-label">{t("wb.sectorLabel")}</label>
                <input
                  className="input"
                  value={newSector}
                  onChange={(e) => {
                    sectorTouchedRef.current = Boolean(e.target.value.trim());
                    setNewSector(e.target.value);
                  }}
                  placeholder={t("wb.optionalAutoPlaceholder")}
                />
              </div>
              <div>
                <label className="field-label">{t("wb.categoryFieldLabel")}</label>
                <select
                  className="select"
                  value={newCategory}
                  onChange={(e) => setNewCategory(e.target.value)}
                >
                  <option value="">{t("wb.uncategorized")}</option>
                  {categories.map((cat) => (
                    <option key={cat} value={cat}>{cat}</option>
                  ))}
                </select>
              </div>
            </div>
            {lookupHint && (
              <div style={{ fontSize: 11, color: lookupBusy ? "var(--text-secondary)" : "var(--text-muted)", marginBottom: 8 }}>
                {lookupHint}
              </div>
            )}
            <label
              style={{
                display: "flex",
                alignItems: "center",
                gap: 6,
                fontSize: 12,
                color: "var(--text-secondary)",
                marginBottom: 12,
                cursor: "pointer",
              }}
            >
              <input
                type="checkbox"
                checked={newCollectNews}
                onChange={(e) => setNewCollectNews(e.target.checked)}
              />
              {t("wb.addCollectNews")}
            </label>
            <div style={{ display: "flex", justifyContent: "flex-end", gap: 8 }}>
              <button type="button" className="btn" onClick={() => setAddModalOpen(false)}>{t("wb.cancel")}</button>
              <button type="submit" className="btn btn-primary" disabled={addBusy}>
                {addBusy ? t("wb.addingTicker") : t("wb.confirmAdd")}
              </button>
            </div>
          </form>
        </div>
      )}
    </div>
  );
}

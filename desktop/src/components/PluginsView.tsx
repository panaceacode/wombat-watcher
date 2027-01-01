import { useEffect, useState } from "react";
import { Copy, FolderPlus, Plus, Play, RefreshCw, RotateCcw, Send, Trash2 } from "lucide-react";
import { api } from "../api/client";
import {
  localizeNotifierName,
  localizeSourceName,
  localizeStrategy,
  useI18n,
} from "../i18n";
import { parseNumberWithFallback, parseParamsJson } from "../utils/validation";
import type {
  LangfusePublicConfig,
  MCPPreset,
  MCPServerConfig,
  NotifierConfig,
  ProviderConfig,
  QueueItem,
  QuoteProvidersResponse,
  QuoteStatus,
  SourceConfig,
  StrategyPack,
  TickerProfile,
  TrajectoryEntry,
  ValuationResult,
} from "../types";

interface Props {
  tickers: TickerProfile[];
  strategies: StrategyPack[];
  externalMounts: string[];
  hiddenBuiltins?: string[];
  sources: SourceConfig[];
  quoteProviders: QuoteProvidersResponse | null;
  quoteStatus: QuoteStatus | null;
  jumpSubTab?: { tab: "strategies" | "sources" | "notifiers" | "providers" | "mcp"; seq: number } | null;
  notifiers: NotifierConfig[];
  providers: ProviderConfig | null;
  mcpServers?: MCPServerConfig[];
  mcpPresets?: MCPPreset[];
  langfuse?: LangfusePublicConfig | null;
  queueStats: Record<string, number>;
  queueItems: QueueItem[];
  trajectory: TrajectoryEntry[];
  onRefreshAll: () => Promise<void>;
  onToast: (msg: string) => void;
}

export function PluginsView({
  tickers,
  strategies,
  externalMounts,
  hiddenBuiltins = [],
  sources,
  quoteProviders,
  quoteStatus,
  jumpSubTab = null,
  notifiers,
  providers,
  mcpServers = [],
  mcpPresets = [],
  langfuse = null,
  queueStats,
  queueItems,
  trajectory,
  onRefreshAll,
  onToast,
}: Props) {
  const { locale, t } = useI18n();
  const [subTab, setSubTab] = useState<"strategies" | "sources" | "notifiers" | "providers" | "mcp">(() => {
    try {
      const saved = window.localStorage.getItem("wombat_plugins_subtab");
      if (saved === "strategies" || saved === "sources" || saved === "notifiers" || saved === "providers" || saved === "mcp") {
        return saved;
      }
    } catch {
      // ignore storage errors
    }
    return "strategies";
  });

  useEffect(() => {
    try {
      window.localStorage.setItem("wombat_plugins_subtab", subTab);
    } catch {
      // ignore storage errors
    }
  }, [subTab]);

  useEffect(() => {
    if (jumpSubTab?.tab) {
      setSubTab(jumpSubTab.tab);
    }
  }, [jumpSubTab?.seq, jumpSubTab?.tab]);

  // Quote provider config drafts
  const [selectedQuoteProv, setSelectedQuoteProv] = useState<string>("");
  const [quoteCfgDrafts, setQuoteCfgDrafts] = useState<Record<string, Record<string, string>>>({});
  const [quoteBusy, setQuoteBusy] = useState(false);

  const activeQuoteId = selectedQuoteProv || quoteProviders?.active_provider || "yahoo";
  const currentQuoteItem =
    quoteProviders?.providers.find((p) => p.provider_id === activeQuoteId) || quoteProviders?.providers[0] || null;
  const effectiveQuoteCfg: Record<string, string> = currentQuoteItem
    ? Object.fromEntries(
        Object.entries(currentQuoteItem.config || {}).map(([k, v]) => [
          k,
          quoteCfgDrafts[currentQuoteItem.provider_id]?.[k] ?? String(v ?? ""),
        ])
      )
    : {};

  function buildQuoteConfigPayload(pid: string): Record<string, unknown> {
    const item = quoteProviders?.providers.find((p) => p.provider_id === pid);
    if (!item) return {};
    const out: Record<string, unknown> = {};
    for (const [k, origVal] of Object.entries(item.config || {})) {
      const raw = quoteCfgDrafts[pid]?.[k];
      if (raw === undefined) {
        out[k] = origVal;
      } else if (typeof origVal === "number") {
        const parsed = Number(raw);
        out[k] = Number.isFinite(parsed) ? parsed : origVal;
      } else {
        out[k] = raw;
      }
    }
    return out;
  }

  async function handleSaveQuoteProvider() {
    if (!currentQuoteItem) return;
    setQuoteBusy(true);
    try {
      await api.updateQuoteProviders({
        active_provider: currentQuoteItem.provider_id,
        configs: {
          [currentQuoteItem.provider_id]: buildQuoteConfigPayload(currentQuoteItem.provider_id),
        },
      });
      setQuoteCfgDrafts((prev) => {
        const next = { ...prev };
        delete next[currentQuoteItem.provider_id];
        return next;
      });
      await onRefreshAll();
      onToast(t("plugins.toastQuoteSaved", { name: currentQuoteItem.name }));
    } catch (err) {
      onToast(t("plugins.toastQuoteSaveFailed", { err: String(err) }));
    } finally {
      setQuoteBusy(false);
    }
  }

  async function handleTestQuoteProvider() {
    if (!currentQuoteItem) return;
    setQuoteBusy(true);
    try {
      // Save current selection/config first if modified, then test
      if (quoteCfgDrafts[currentQuoteItem.provider_id]) {
        await api.updateQuoteProviders({
          configs: { [currentQuoteItem.provider_id]: buildQuoteConfigPayload(currentQuoteItem.provider_id) },
        });
      }
      const res = await api.testQuoteProvider(currentQuoteItem.provider_id);
      onToast(res.message);
    } catch (err) {
      onToast(t("plugins.toastQuoteTestFailed", { err: String(err) }));
    } finally {
      setQuoteBusy(false);
    }
  }

  async function handleReloadCustomQuotes() {
    setQuoteBusy(true);
    try {
      await api.reloadQuoteProviders();
      await onRefreshAll();
      onToast(t("plugins.toastQuoteReloaded"));
    } catch (err) {
      onToast(t("plugins.toastQuoteSaveFailed", { err: String(err) }));
    } finally {
      setQuoteBusy(false);
    }
  }

  // Strategy editor state
  const [editingId, setEditingId] = useState<string | null>(null);
  const [sName, setSName] = useState("");
  const [sDesc, setSDesc] = useState("");
  const [sLens, setSLens] = useState("");
  const [sChecklist, setSChecklist] = useState("");
  const [sFormula, setSFormula] = useState("fcf_per_share * target_fcf_multiple");
  const [sFallback, setSFallback] = useState("forward_eps * target_pe");
  const [sValLabel, setSValLabel] = useState("Custom Multiple");
  const [sParamsText, setSParamsText] = useState('{"target_fcf_multiple": 28, "target_pe": 24, "required_return": 0.1}');
  const [sUnderMos, setSUnderMos] = useState("20");
  const [sOverMos, setSOverMos] = useState("-15");
  const [sTriggers, setSTriggers] = useState<string[] | null>(null);
  const [sPushMinImpact, setSPushMinImpact] = useState<number | null>(null);
  const [testSym, setTestSym] = useState("GOOGL");
  const [previewVal, setPreviewVal] = useState<ValuationResult | null>(null);

  // External SKILL.md mount
  const [mountPath, setMountPath] = useState("");

  // Custom RSS
  const [rssName, setRssName] = useState("");
  const [rssUrl, setRssUrl] = useState("");
  const [rssSyms, setRssSyms] = useState("");

  // Source & Notifier drafts
  const [sourceApiKeyDrafts, setSourceApiKeyDrafts] = useState<Record<string, string>>({});
  const [notifierDrafts, setNotifierDrafts] = useState<Record<string, Record<string, string>>>({});

  // Provider draft
  const [provDraft, setProvDraft] = useState<ProviderConfig | null>(null);
  const [provDirty, setProvDirty] = useState(false);

  // Langfuse draft
  const [lfEnabled, setLfEnabled] = useState(false);
  const [lfHost, setLfHost] = useState("https://cloud.langfuse.com");
  const [lfEnv, setLfEnv] = useState("local");
  const [lfPubKey, setLfPubKey] = useState("");
  const [lfSecKey, setLfSecKey] = useState("");
  const [lfDirty, setLfDirty] = useState(false);
  const [lfBusy, setLfBusy] = useState(false);

  useEffect(() => {
    if (!langfuse || lfDirty) return;
    setLfEnabled(Boolean(langfuse.enabled));
    setLfHost(langfuse.host || "https://cloud.langfuse.com");
    setLfEnv(langfuse.environment || "local");
    setLfPubKey(langfuse.public_key || "");
    setLfSecKey(langfuse.secret_key || "");
  }, [langfuse, lfDirty]);

  async function handleSaveLangfuse() {
    setLfBusy(true);
    try {
      const saved = await api.updateLangfuse({
        enabled: lfEnabled,
        host: lfHost.trim(),
        environment: lfEnv.trim() || "local",
        public_key: lfPubKey.trim(),
        secret_key: lfSecKey.trim(),
      });
      setLfDirty(false);
      setLfSecKey(saved.secret_key || "");
      await onRefreshAll();
      onToast(t("plugins.lfToastSaved", { mode: saved.status.mode }));
    } catch (err) {
      onToast(t("plugins.lfToastSaveFailed", { err: String(err) }));
    } finally {
      setLfBusy(false);
    }
  }

  async function handleTestLangfuse() {
    setLfBusy(true);
    try {
      const res = await api.testLangfuse({
        enabled: true,
        host: lfHost.trim(),
        environment: lfEnv.trim() || "local",
        public_key: lfPubKey.trim(),
        secret_key: lfSecKey.trim(),
      });
      if (res.ok) {
        onToast(t("plugins.lfToastTestOk", { ms: String(res.latency_ms) }));
      } else {
        onToast(t("plugins.lfToastTestFail", { err: res.error || "auth failed" }));
      }
    } catch (err) {
      onToast(t("plugins.lfToastTestFail", { err: String(err) }));
    } finally {
      setLfBusy(false);
    }
  }

  // MCP Server form & import state
  const [mcpEditingId, setMcpEditingId] = useState<string | null>(null);
  const [mcpName, setMcpName] = useState("");
  const [mcpTransport, setMcpTransport] = useState<"stdio" | "http" | "sse">("stdio");
  const [mcpCommand, setMcpCommand] = useState("");
  const [mcpArgs, setMcpArgs] = useState("");
  const [mcpUrl, setMcpUrl] = useState("");
  const [mcpApproval, setMcpApproval] = useState<"auto" | "confirm">("confirm");
  const [mcpDesc, setMcpDesc] = useState("");
  const [mcpEnvText, setMcpEnvText] = useState("{}");
  const [mcpHeadersText, setMcpHeadersText] = useState("{}");
  const [mcpImportText, setMcpImportText] = useState("");
  const [mcpBusyId, setMcpBusyId] = useState<string | null>(null);
  const [mcpExpandedId, setMcpExpandedId] = useState<string | null>(null);
  const [mcpCat, setMcpCat] = useState<"all" | "search_web" | "docs_notes" | "browser_dev" | "communication">("all");
  const [activePreset, setActivePreset] = useState<MCPPreset | null>(null);
  const [presetValues, setPresetValues] = useState<Record<string, string>>({});
  const [presetApproval, setPresetApproval] = useState<"auto" | "confirm">("confirm");
  const [presetBusy, setPresetBusy] = useState(false);
  const [customModalOpen, setCustomModalOpen] = useState(false);
  const [customJsonMode, setCustomJsonMode] = useState(false);

  function openPresetDialog(preset: MCPPreset) {
    const existing = mcpServers.find((s) => s.server_id === preset.preset_id);
    const defaults: Record<string, string> = {};
    for (const f of preset.fields) {
      defaults[f.name] = f.default || "";
    }
    setPresetValues(defaults);
    setPresetApproval(existing?.approval_mode || preset.default_approval);
    setActivePreset(preset);
  }

  async function handleInstallPreset() {
    if (!activePreset || presetBusy) return;
    setPresetBusy(true);
    try {
      const res = await api.installMcpPreset(activePreset.preset_id, {
        values: presetValues,
        approval_mode: presetApproval,
        auto_sync: true,
      });
      await onRefreshAll();
      setActivePreset(null);
      const dispName = locale === "zh" ? activePreset.display_name_zh : activePreset.display_name;
      onToast(
        res.sync?.ok
          ? t("plugins.mcpToastInstalled", { name: dispName, count: res.sync.tool_count })
          : res.sync?.message || t("plugins.mcpToastSaved", { name: dispName })
      );
    } catch (err) {
      onToast(t("plugins.mcpToastSaveFailed", { err: String(err) }));
    } finally {
      setPresetBusy(false);
    }
  }

  function resetMcpForm() {
    setMcpEditingId(null);
    setMcpName("");
    setMcpTransport("stdio");
    setMcpCommand("");
    setMcpArgs("");
    setMcpUrl("");
    setMcpApproval("confirm");
    setMcpDesc("");
    setMcpEnvText("{}");
    setMcpHeadersText("{}");
  }

  function loadMcpToForm(s: MCPServerConfig) {
    setMcpEditingId(s.server_id);
    setMcpName(s.name);
    setMcpTransport(s.transport);
    setMcpCommand(s.command);
    setMcpArgs((s.args || []).join(" "));
    setMcpUrl(s.url);
    setMcpApproval(s.approval_mode);
    setMcpDesc(s.description);
    setMcpEnvText(JSON.stringify(s.env || {}, null, 2));
    setMcpHeadersText(JSON.stringify(s.headers || {}, null, 2));
  }

  async function handleSaveMcp() {
    const name = mcpName.trim();
    if (!name) return;
    let envObj: Record<string, string> = {};
    let headersObj: Record<string, string> = {};
    try {
      const parsed = mcpEnvText.trim() ? JSON.parse(mcpEnvText) : {};
      if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) throw new Error("env");
      envObj = parsed;
    } catch {
      onToast(t("plugins.mcpToastJsonErr", { field: "Env" }));
      return;
    }
    try {
      const parsed = mcpHeadersText.trim() ? JSON.parse(mcpHeadersText) : {};
      if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) throw new Error("headers");
      headersObj = parsed;
    } catch {
      onToast(t("plugins.mcpToastJsonErr", { field: "Headers" }));
      return;
    }
    try {
      await api.saveMcpServer({
        server_id: mcpEditingId || undefined,
        name,
        transport: mcpTransport,
        command: mcpCommand.trim(),
        args: mcpArgs.trim() ? mcpArgs.trim().split(/\s+/) : [],
        url: mcpUrl.trim(),
        approval_mode: mcpApproval,
        description: mcpDesc.trim(),
        env: envObj,
        headers: headersObj,
        enabled: true,
      });
      await onRefreshAll();
      resetMcpForm();
      setCustomModalOpen(false);
      onToast(t("plugins.mcpToastSaved", { name }));
    } catch (err) {
      onToast(t("plugins.mcpToastSaveFailed", { err: String(err) }));
    }
  }

  async function handleImportMcpJson() {
    if (!mcpImportText.trim()) return;
    try {
      const res = await api.importMcpServers(mcpImportText.trim());
      setMcpImportText("");
      await onRefreshAll();
      setCustomModalOpen(false);
      onToast(t("plugins.mcpToastImported", { count: res.imported.length }));
    } catch (err) {
      onToast(t("plugins.mcpToastImportFailed", { err: String(err) }));
    }
  }

  function loadStrategyToForm(p: StrategyPack) {
    const loc = localizeStrategy(locale, p);
    setEditingId(p.read_only ? null : p.id);
    setSName(loc.name);
    setSDesc(loc.description);
    setSLens(p.lens_md);
    setSChecklist(p.checklist.join("\n"));
    setSFormula(p.valuation.formula);
    setSFallback(p.valuation.fallback_formula || "");
    setSValLabel(p.valuation.label);
    setSParamsText(JSON.stringify(p.valuation.params || {}, null, 2));
    setSUnderMos(String(p.valuation.undervalued_mos_pct));
    setSOverMos(String(p.valuation.overvalued_mos_pct));
    setSTriggers(p.triggers);
    setSPushMinImpact(p.push_min_impact);
    setPreviewVal(null);
  }

  function resetNewStrategy() {
    setEditingId(null);
    setSName("");
    setSDesc("");
    setSLens(t("plugins.defaultLens"));
    setSChecklist(t("plugins.defaultChecklist"));
    setSFormula("fcf_per_share * target_fcf_multiple");
    setSFallback("forward_eps * target_pe");
    setSValLabel(t("plugins.valLabelDefault"));
    setSParamsText('{"target_fcf_multiple": 26, "target_pe": 22, "required_return": 0.1}');
    setSUnderMos("20");
    setSOverMos("-15");
    setSTriggers(null);
    setSPushMinImpact(null);
    setPreviewVal(null);
  }

  function parseParams(): Record<string, number> | null {
    const parsed = parseParamsJson(sParamsText, locale);
    if (!parsed.ok) {
      onToast(parsed.error);
      return null;
    }
    return parsed.value;
  }

  async function handlePreviewValuation() {
    const params = parseParams();
    if (params === null) return;
    try {
      const res = await api.previewValuation(testSym, {
        method: "custom_formula",
        label: sValLabel || t("plugins.valLabelDefault"),
        formula: sFormula,
        fallback_formula: sFallback,
        params,
        undervalued_mos_pct: parseNumberWithFallback(sUnderMos, 20),
        overvalued_mos_pct: parseNumberWithFallback(sOverMos, -15),
        enable_custom_script: false,
      });
      setPreviewVal(res);
    } catch (err) {
      onToast(t("plugins.toastPreviewFailed", { err: String(err) }));
    }
  }

  async function handleSaveStrategy() {
    if (!sName.trim()) {
      onToast(t("plugins.toastNeedName"));
      return;
    }
    const params = parseParams();
    if (params === null) return;
    const payload: Record<string, unknown> = {
      name: sName.trim(),
      description: sDesc.trim(),
      lens_md: sLens,
      checklist: sChecklist.split("\n").map((l) => l.trim()).filter(Boolean),
      valuation: {
        method: "custom_formula",
        label: sValLabel.trim() || t("plugins.valLabelDefault"),
        formula: sFormula.trim(),
        fallback_formula: sFallback.trim(),
        params,
        undervalued_mos_pct: parseNumberWithFallback(sUnderMos, 20),
        overvalued_mos_pct: parseNumberWithFallback(sOverMos, -15),
        enable_custom_script: false,
      },
    };
    if (sTriggers !== null) payload.triggers = sTriggers;
    if (sPushMinImpact !== null) payload.push_min_impact = sPushMinImpact;
    try {
      if (editingId) {
        const updated = await api.updateStrategy(editingId, payload);
        setSTriggers(updated.triggers);
        setSPushMinImpact(updated.push_min_impact);
        onToast(t("plugins.toastStrategyUpdated", { name: String(payload.name) }));
      } else {
        const created = await api.createStrategy(payload);
        setEditingId(created.id);
        setSTriggers(created.triggers);
        setSPushMinImpact(created.push_min_impact);
        onToast(t("plugins.toastStrategyCreated", { name: created.name }));
      }
      await onRefreshAll();
    } catch (err) {
      onToast(t("plugins.toastStrategySaveFailed", { err: String(err) }));
    }
  }

  async function handleMountExternal() {
    if (!mountPath.trim()) return;
    try {
      const res = await api.mountExternalSkill(mountPath.trim());
      setMountPath("");
      await onRefreshAll();
      onToast(t("plugins.toastMounted", { count: res.mounted.length }));
    } catch (err) {
      onToast(t("plugins.toastMountFailed", { err: String(err) }));
    }
  }

  async function handleAddRss() {
    if (!rssUrl.trim()) return;
    try {
      await api.addCustomRss(
        rssName.trim() || rssUrl.trim(),
        rssUrl.trim(),
        rssSyms.split(",").map((s) => s.trim()).filter(Boolean)
      );
      setRssName("");
      setRssUrl("");
      setRssSyms("");
      await onRefreshAll();
      onToast(t("plugins.toastRssAdded"));
    } catch (err) {
      onToast(t("plugins.toastRssAddFailed", { err: String(err) }));
    }
  }

  async function handleSaveProviders() {
    const draft = provDraft || providers;
    if (!draft) return;
    try {
      const updated = await api.updateProviders(draft as unknown as Record<string, unknown>);
      setProvDraft(updated);
      setProvDirty(false);
      await onRefreshAll();
      onToast(t("plugins.toastProvSaved"));
    } catch (err) {
      onToast(t("plugins.toastProvSaveFailed", { err: String(err) }));
    }
  }

  function applyProviderPreset(
    presetName: string,
    baseUrl: string,
    fastModel: string,
    reasoningModel: string,
    isLocal = false
  ) {
    if (!effectiveProv) return;
    setProvDirty(true);
    setProvDraft({
      ...effectiveProv,
      fast_model: {
        ...effectiveProv.fast_model,
        provider_type: "openai_compat",
        base_url: baseUrl,
        model: fastModel,
        ...(isLocal ? { api_key: "" } : {}),
      },
      reasoning_model: {
        ...effectiveProv.reasoning_model,
        provider_type: "openai_compat",
        base_url: baseUrl,
        model: reasoningModel,
        ...(isLocal ? { api_key: "" } : {}),
      },
    });
    onToast(isLocal ? t("plugins.presetOllamaApplied") : t("plugins.presetApplied", { name: presetName }));
  }

  const effectiveProv = provDirty && provDraft ? provDraft : providers;

  return (
    <div className="page-scroll">
      <div className="sub-tabs">
        {[
          { id: "strategies", label: t("plugins.tabStrategies", { count: strategies.length }) },
          { id: "sources", label: t("plugins.tabSources", { count: sources.length }) },
          { id: "notifiers", label: t("plugins.tabNotifiers") },
          { id: "providers", label: t("plugins.tabProviders") },
          { id: "mcp", label: t("plugins.tabMcp", { count: mcpServers.length }) },
        ].map((tabItem) => (
          <button
            key={tabItem.id}
            className={`nav-tab ${subTab === tabItem.id ? "active" : ""}`}
            onClick={() => {
              setSubTab(tabItem.id as typeof subTab);
              if (tabItem.id === "providers" && !provDirty && providers) setProvDraft(providers);
            }}
          >
            {tabItem.label}
          </button>
        ))}
      </div>

      {/* Tab 1: Strategies & Custom Valuation */}
      {subTab === "strategies" && (
        <div className="grid-2" style={{ alignItems: "start" }}>
          <div>
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 8, gap: 6, flexWrap: "wrap" }}>
              <strong style={{ fontSize: 13 }}>{t("plugins.loadedStrategies")}</strong>
              <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
                {hiddenBuiltins.length > 0 && (
                  <button
                    className="btn btn-sm"
                    onClick={async () => {
                      try {
                        await api.restoreBuiltinStrategies();
                        await onRefreshAll();
                        onToast(t("plugins.toastRestoredBuiltins"));
                      } catch (err) {
                        onToast(t("plugins.toastRestoreFailed", { err: String(err) }));
                      }
                    }}
                  >
                    <RotateCcw size={11} /> {t("plugins.restoreBuiltins", { count: hiddenBuiltins.length })}
                  </button>
                )}
                <button className="btn btn-sm btn-primary" onClick={resetNewStrategy}>
                  <Plus size={12} /> {t("plugins.newStrategy")}
                </button>
              </div>
            </div>
            {strategies.map((s) => {
              const loc = localizeStrategy(locale, s);
              return (
                <div key={s.id} className="card">
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-start", gap: 8 }}>
                    <div>
                      <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
                        <strong>{loc.name}</strong>
                        <span
                          className={`pill ${
                            s.source === "custom"
                              ? "green"
                              : s.source === "external_skill" || s.is_override
                              ? "amber"
                              : ""
                          }`}
                        >
                          {s.source === "builtin"
                            ? s.is_override
                              ? t("plugins.badgeBuiltinModified")
                              : t("plugins.badgeBuiltin")
                            : s.source === "custom"
                            ? t("plugins.badgeCustom")
                            : t("plugins.badgeExternal")}
                        </span>
                      </div>
                      <div style={{ fontSize: 11.5, color: "var(--text-secondary)", marginTop: 3 }}>{loc.description}</div>
                      <div style={{ fontSize: 11, color: "var(--text-muted)", marginTop: 4 }}>
                        {t("plugins.formulaLine")} <code>{s.valuation.formula}</code>
                      </div>
                    </div>
                    <div style={{ display: "flex", gap: 4 }}>
                      <button
                        className="btn btn-sm"
                        onClick={async () => {
                          try {
                            const c = await api.cloneStrategy(s.id);
                            await onRefreshAll();
                            loadStrategyToForm(c);
                            onToast(t("plugins.toastCloned", { name: c.name }));
                          } catch (err) {
                            onToast(t("plugins.toastCloneFailed", { err: String(err) }));
                          }
                        }}
                        title={t("plugins.cloneTitle")}
                      >
                        <Copy size={11} />
                      </button>
                      {!s.read_only && (
                        <>
                          {s.source === "builtin" && s.is_override && (
                            <button
                              className="btn btn-sm"
                              onClick={async () => {
                                try {
                                  const resetPack = await api.resetStrategy(s.id);
                                  await onRefreshAll();
                                  if (editingId === s.id) loadStrategyToForm(resetPack);
                                  onToast(t("plugins.toastReset", { name: localizeStrategy(locale, resetPack).name }));
                                } catch (err) {
                                  onToast(t("plugins.toastResetFailed", { err: String(err) }));
                                }
                              }}
                              title={t("plugins.resetDefault")}
                            >
                              <RotateCcw size={11} /> {t("plugins.resetDefault")}
                            </button>
                          )}
                          <button className="btn btn-sm" onClick={() => loadStrategyToForm(s)}>{t("plugins.edit")}</button>
                          <button
                            className="btn btn-danger btn-sm"
                            disabled={strategies.length <= 1}
                            title={strategies.length <= 1 ? t("plugins.minOneStrategyTitle") : undefined}
                            onClick={async () => {
                              try {
                                await api.deleteStrategy(s.id);
                                if (editingId === s.id) resetNewStrategy();
                                await onRefreshAll();
                                onToast(t("plugins.toastDeleted", { name: loc.name }));
                              } catch (err) {
                                onToast(t("plugins.toastDeleteFailed", { err: String(err) }));
                              }
                            }}
                          >
                            <Trash2 size={11} />
                          </button>
                        </>
                      )}
                    </div>
                  </div>
                </div>
              );
            })}

            {/* External SKILL.md mount */}
            <div className="card">
              <div style={{ fontWeight: 600, fontSize: 12.5, marginBottom: 4, display: "flex", alignItems: "center", gap: 5 }}>
                <FolderPlus size={13} /> {t("plugins.externalTitle")}
              </div>
              <p style={{ fontSize: 11.5, color: "var(--text-muted)", margin: "0 0 8px" }}>
                {t("plugins.externalDesc")}
                <code>~/my-strategies</code>
                {t("plugins.externalDescEnd")}
              </p>
              <div style={{ display: "flex", gap: 6 }}>
                <input className="input" placeholder="/path/to/external/skills" value={mountPath} onChange={(e) => setMountPath(e.target.value)} />
                <button className="btn btn-sm" onClick={handleMountExternal}>{t("plugins.mountBtn")}</button>
              </div>
              {externalMounts.map((mp) => (
                <div key={mp} style={{ display: "flex", justifyContent: "space-between", alignItems: "center", fontSize: 11.5, marginTop: 6 }}>
                  <code style={{ overflow: "hidden", textOverflow: "ellipsis" }}>{mp}</code>
                  <button
                    className="btn btn-ghost btn-sm"
                    onClick={async () => {
                      try {
                        await api.unmountExternalSkill(mp);
                        await onRefreshAll();
                        onToast(t("plugins.toastUnmounted", { path: mp }));
                      } catch (err) {
                        onToast(t("plugins.toastUnmountFailed", { err: String(err) }));
                      }
                    }}
                  >
                    {t("plugins.unmountBtn")}
                  </button>
                </div>
              ))}
            </div>
          </div>

          {/* Visual Strategy + Custom Decimal Valuation Editor */}
          <div className="card">
            <h3 style={{ margin: "0 0 10px", fontSize: 14 }}>
              {editingId ? t("plugins.editorEditTitle", { id: editingId }) : t("plugins.editorNewTitle")}
            </h3>
            <div style={{ marginBottom: 8 }}>
              <label className="field-label">{t("plugins.sNameLabel")}</label>
              <input className="input" value={sName} onChange={(e) => setSName(e.target.value)} placeholder={t("plugins.sNamePlaceholder")} />
            </div>
            <div style={{ marginBottom: 8 }}>
              <label className="field-label">{t("plugins.sDescLabel")}</label>
              <input className="input" value={sDesc} onChange={(e) => setSDesc(e.target.value)} placeholder={t("plugins.sDescPlaceholder")} />
            </div>
            <div className="grid-2" style={{ marginBottom: 8 }}>
              <div>
                <label className="field-label">{t("plugins.valLabel")}</label>
                <input className="input" value={sValLabel} onChange={(e) => setSValLabel(e.target.value)} />
              </div>
              <div>
                <label className="field-label">{t("plugins.mosBoundsLabel")}</label>
                <div style={{ display: "flex", gap: 6 }}>
                  <input className="input tabular" value={sUnderMos} onChange={(e) => setSUnderMos(e.target.value)} />
                  <input className="input tabular" value={sOverMos} onChange={(e) => setSOverMos(e.target.value)} />
                </div>
              </div>
            </div>
            <div style={{ marginBottom: 8 }}>
              <label className="field-label">{t("plugins.formulaField")}</label>
              <input className="input" style={{ fontFamily: "monospace" }} value={sFormula} onChange={(e) => setSFormula(e.target.value)} />
              <div style={{ fontSize: 11, color: "var(--text-muted)", marginTop: 3 }}>
                {t("plugins.formulaVars")}{" "}
                <code>eps, forward_eps, fcf_per_share, bvps, roe, revenue_growth, net_margin, price</code>
                {t("plugins.formulaVarsSuffix")}
              </div>
            </div>
            <div style={{ marginBottom: 8 }}>
              <label className="field-label">{t("plugins.fallbackField")}</label>
              <input className="input" style={{ fontFamily: "monospace" }} value={sFallback} onChange={(e) => setSFallback(e.target.value)} />
            </div>
            <div style={{ marginBottom: 8 }}>
              <label className="field-label">{t("plugins.paramsField")}</label>
              <textarea className="textarea" style={{ fontFamily: "monospace", minHeight: 62 }} value={sParamsText} onChange={(e) => setSParamsText(e.target.value)} />
            </div>

            {/* Live Decimal Formula Tester */}
            <div style={{ background: "var(--bg-canvas)", border: "1px solid var(--border)", borderRadius: 8, padding: 10, marginBottom: 10 }}>
              <div style={{ display: "flex", gap: 8, alignItems: "center" }}>
                <span style={{ fontSize: 11.5, fontWeight: 600 }}>{t("plugins.previewTitle")}</span>
                <select className="select" style={{ width: 110 }} value={testSym} onChange={(e) => setTestSym(e.target.value)}>
                  {tickers.map((tk) => <option key={tk.symbol} value={tk.symbol}>{tk.symbol}</option>)}
                </select>
                <button className="btn btn-sm" onClick={handlePreviewValuation}>
                  <Play size={11} /> {t("plugins.previewBtn")}
                </button>
              </div>
              {previewVal && (
                <div style={{ marginTop: 8, fontSize: 12 }} className="tabular">
                  {previewVal.error ? (
                    <span style={{ color: "var(--accent-crimson)" }}>{t("plugins.previewErr", { err: previewVal.error })}</span>
                  ) : (
                    <>
                      {t("plugins.previewSummary", {
                        price: previewVal.current_price?.toFixed(2) ?? "—",
                        fair: previewVal.fair_value?.toFixed(2) ?? "—",
                        mos: previewVal.margin_of_safety_pct?.toFixed(2) ?? "—",
                      })}
                      <span className={`pill ${previewVal.zone === "undervalued" ? "green" : previewVal.zone === "overvalued" ? "red" : ""}`}>
                        {t(`wb.zone.${previewVal.zone}`)}
                      </span>
                    </>
                  )}
                </div>
              )}
            </div>

            <div style={{ marginBottom: 8 }}>
              <label className="field-label">{t("plugins.lensField")}</label>
              <textarea className="textarea" style={{ minHeight: 90 }} value={sLens} onChange={(e) => setSLens(e.target.value)} />
            </div>
            <div style={{ marginBottom: 12 }}>
              <label className="field-label">{t("plugins.checklistField")}</label>
              <textarea className="textarea" style={{ minHeight: 70 }} value={sChecklist} onChange={(e) => setSChecklist(e.target.value)} />
            </div>
            <button className="btn btn-primary" style={{ width: "100%" }} onClick={handleSaveStrategy}>
              {t("plugins.saveStrategy")}
            </button>
          </div>
        </div>
      )}

      {/* Tab 2: Live Quote Provider, Sources, Queue & Trajectory */}
      {subTab === "sources" && (
        <div>
          {quoteProviders && currentQuoteItem && (
            <div className="card" style={{ marginBottom: 14 }}>
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, marginBottom: 8 }}>
                <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                  <strong style={{ fontSize: 13.5 }}>{t("plugins.quoteSection")}</strong>
                  <span className={`pill ${quoteStatus?.connected ? "green" : "amber"}`}>
                    {quoteStatus?.connected ? t("plugins.quoteConnected") : t("plugins.quoteDisconnected")}
                    {quoteStatus?.market_state ? ` · ${quoteStatus.market_state}` : ""}
                  </span>
                </div>
                <div style={{ display: "flex", gap: 6 }}>
                  <button className="btn btn-sm" disabled={quoteBusy} onClick={handleReloadCustomQuotes}>
                    <RefreshCw size={11} /> {t("plugins.quoteReloadBtn")}
                  </button>
                  <button className="btn btn-sm" disabled={quoteBusy} onClick={handleTestQuoteProvider}>
                    {t("plugins.testConn")}
                  </button>
                  <button className="btn btn-primary btn-sm" disabled={quoteBusy} onClick={handleSaveQuoteProvider}>
                    {t("plugins.quoteSaveBtn")}
                  </button>
                </div>
              </div>

              <div className="grid-2" style={{ marginBottom: 8 }}>
                <div>
                  <label className="field-label">{t("plugins.quoteActiveLabel")}</label>
                  <select
                    className="select"
                    value={activeQuoteId}
                    onChange={(e) => setSelectedQuoteProv(e.target.value)}
                  >
                    {quoteProviders.providers.map((p) => (
                      <option key={p.provider_id} value={p.provider_id}>
                        {p.name} {p.is_custom ? "(Custom)" : ""}
                      </option>
                    ))}
                  </select>
                </div>
                <div style={{ fontSize: 11.5, color: "var(--text-secondary)", alignSelf: "end", paddingBottom: 4 }}>
                  {currentQuoteItem.description}
                </div>
              </div>

              {currentQuoteItem.config_fields.length > 0 && (
                <div className="grid-2" style={{ marginBottom: 8 }}>
                  {currentQuoteItem.config_fields.map((f) => (
                    <div key={f.key}>
                      <label className="field-label">{f.label}</label>
                      <input
                        className="input tabular"
                        type={f.type === "password" ? "password" : "text"}
                        value={effectiveQuoteCfg[f.key] ?? ""}
                        placeholder={f.placeholder || ""}
                        onChange={(e) =>
                          setQuoteCfgDrafts((prev) => ({
                            ...prev,
                            [currentQuoteItem.provider_id]: {
                              ...(prev[currentQuoteItem.provider_id] || {}),
                              [f.key]: e.target.value,
                            },
                          }))
                        }
                      />
                    </div>
                  ))}
                </div>
              )}

              {quoteStatus?.error && (
                <div style={{ fontSize: 11.5, color: "var(--accent-crimson)", marginBottom: 6 }}>
                  {quoteStatus.error}
                </div>
              )}
            </div>
          )}

          <div className="grid-2">
            <div>
              <div className="section-label">{t("plugins.sourcesSection")}</div>
              {sources.map((src) => {
                const srcName = localizeSourceName(locale, src.source_id, src.name);
                const hasApiKeyField =
                  src.config && typeof src.config === "object" && Object.prototype.hasOwnProperty.call(src.config, "api_key");
                const apiKeyDraft =
                  sourceApiKeyDrafts[src.source_id] !== undefined
                    ? sourceApiKeyDrafts[src.source_id]
                    : String(src.config?.api_key || "");
                return (
                  <div key={src.source_id} className="card">
                    <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
                      <div>
                        <strong style={{ fontSize: 13 }}>{srcName}</strong>
                        <div style={{ fontSize: 11.5, color: "var(--text-muted)" }}>
                          {t("plugins.sourceMeta", { type: src.source_type, sec: src.poll_interval_seconds })}
                        </div>
                      </div>
                      <div style={{ display: "flex", gap: 6 }}>
                        <button
                          className={`btn btn-sm ${src.enabled ? "btn-emerald" : ""}`}
                          onClick={async () => {
                            try {
                              await api.updateSource(src.source_id, { enabled: !src.enabled });
                              await onRefreshAll();
                            } catch (err) {
                              onToast(t("plugins.toastSourceToggleFailed", { err: String(err) }));
                            }
                          }}
                        >
                          {src.enabled ? t("plugins.running") : t("plugins.stopped")}
                        </button>
                        {src.source_id.startsWith("rss_custom_") && (
                          <button
                            className="btn btn-danger btn-sm"
                            onClick={async () => {
                              try {
                                await api.deleteSource(src.source_id);
                                await onRefreshAll();
                                onToast(t("plugins.toastSourceDeleted", { name: srcName }));
                              } catch (err) {
                                onToast(t("plugins.toastSourceDeleteFailed", { err: String(err) }));
                              }
                            }}
                          >
                            <Trash2 size={11} />
                          </button>
                        )}
                      </div>
                    </div>
                    {hasApiKeyField && (
                      <div style={{ display: "flex", gap: 6, marginTop: 8, alignItems: "center" }}>
                        <input
                          className="input"
                          type="password"
                          value={apiKeyDraft}
                          onChange={(e) =>
                            setSourceApiKeyDrafts((prev) => ({ ...prev, [src.source_id]: e.target.value }))
                          }
                          placeholder={t("plugins.sourceApiKeyHint")}
                        />
                        <button
                          className="btn btn-sm"
                          onClick={async () => {
                            try {
                              await api.updateSource(src.source_id, {
                                config: { api_key: apiKeyDraft.trim() },
                              });
                              setSourceApiKeyDrafts((prev) => {
                                const next = { ...prev };
                                delete next[src.source_id];
                                return next;
                              });
                              await onRefreshAll();
                              onToast(t("plugins.toastSourceSaved", { name: srcName }));
                            } catch (err) {
                              onToast(t("plugins.toastSourceSaveFailed", { name: srcName, err: String(err) }));
                            }
                          }}
                        >
                          {t("plugins.saveConfig")}
                        </button>
                      </div>
                    )}
                  </div>
                );
              })}

              <div className="card">
                <div style={{ fontWeight: 600, fontSize: 12.5, marginBottom: 8 }}>{t("plugins.addRssTitle")}</div>
                <div className="grid-2" style={{ marginBottom: 6 }}>
                  <input className="input" placeholder={t("plugins.rssNamePlaceholder")} value={rssName} onChange={(e) => setRssName(e.target.value)} />
                  <input className="input" placeholder={t("plugins.rssSymsPlaceholder")} value={rssSyms} onChange={(e) => setRssSyms(e.target.value)} />
                </div>
                <div style={{ display: "flex", gap: 6 }}>
                  <input className="input" placeholder="https://example.com/feed.xml" value={rssUrl} onChange={(e) => setRssUrl(e.target.value)} />
                  <button className="btn btn-primary btn-sm" onClick={handleAddRss}>{t("wb.add")}</button>
                </div>
              </div>
            </div>

            <div>
              <div className="section-label">
                <span>
                  {t("plugins.queueSection", {
                    pending: queueStats.pending || 0,
                    done: queueStats.done || 0,
                    failed: queueStats.failed || 0,
                  })}
                </span>
                <button
                  className="btn btn-sm"
                  onClick={async () => {
                    try {
                      const r = await api.drainQueue();
                      await onRefreshAll();
                      onToast(t("plugins.toastDrained", { count: r.processed }));
                    } catch (err) {
                      onToast(t("plugins.toastDrainFailed", { err: String(err) }));
                    }
                  }}
                >
                  {t("plugins.drainBtn")}
                </button>
              </div>
              <div className="card" style={{ maxHeight: 230, overflowY: "auto" }}>
                {queueItems.length === 0 ? (
                  <div style={{ fontSize: 12, color: "var(--text-muted)" }}>{t("plugins.queueEmpty")}</div>
                ) : (
                  queueItems.slice(0, 12).map((q) => (
                    <div key={q.queue_id} style={{ fontSize: 11.5, padding: "4px 0", borderBottom: "1px dashed var(--border)", display: "flex", justifyContent: "space-between" }}>
                      <span><code>{q.job_type}</code> {String(q.payload.symbol || q.payload.macro_id || "")}</span>
                      <span className={`pill ${q.status === "done" ? "green" : q.status === "failed" ? "red" : "amber"}`}>{q.status}</span>
                    </div>
                  ))
                )}
              </div>

              <div className="section-label">{t("plugins.trajectorySection")}</div>
              <div className="card" style={{ maxHeight: 230, overflowY: "auto" }}>
                {trajectory.slice(0, 15).map((tr) => (
                  <div key={tr.seq} style={{ fontSize: 11.5, padding: "4px 0", borderBottom: "1px dashed var(--border)" }}>
                    <span className="pill" style={{ marginRight: 6 }}>{tr.stage}</span>
                    {tr.summary}
                  </div>
                ))}
              </div>
            </div>
          </div>
        </div>
      )}

      {/* Tab 3: Push Notifiers */}
      {subTab === "notifiers" && (
        <div className="grid-2">
          {notifiers.map((n) => {
            const displayName = localizeNotifierName(locale, n.notifier_id, n.name);
            const draftCfg = notifierDrafts[n.notifier_id] || n.config || {};
            const updateField = (k: string, v: string) =>
              setNotifierDrafts((prev) => ({
                ...prev,
                [n.notifier_id]: { ...draftCfg, [k]: v },
              }));
            return (
              <div key={n.notifier_id} className="card">
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 8 }}>
                  <strong style={{ fontSize: 13 }}>{displayName}</strong>
                  <div style={{ display: "flex", gap: 6 }}>
                    <button
                      className="btn btn-sm"
                      onClick={async () => {
                        try {
                          const r = await api.testNotifier(n.notifier_id);
                          onToast(
                            r.ok
                              ? t("plugins.toastNotifierTestOk", { name: displayName, detail: r.detail })
                              : t("plugins.toastNotifierTestFail", { detail: r.detail })
                          );
                        } catch (err) {
                          onToast(t("plugins.toastNotifierTestFail", { detail: String(err) }));
                        }
                      }}
                    >
                      <Send size={11} /> {t("plugins.testBtn")}
                    </button>
                    <button
                      className={`btn btn-sm ${n.enabled ? "btn-emerald" : ""}`}
                      onClick={async () => {
                        try {
                          await api.updateNotifier(n.notifier_id, { enabled: !n.enabled, config: draftCfg });
                          await onRefreshAll();
                        } catch (err) {
                          onToast(t("plugins.toastNotifierUpdateFailed", { err: String(err) }));
                        }
                      }}
                    >
                      {n.enabled ? t("plugins.enabled") : t("plugins.disabled")}
                    </button>
                  </div>
                </div>
                {Object.keys(draftCfg).length > 0 && (
                  <div style={{ display: "flex", flexDirection: "column", gap: 6, marginBottom: 8 }}>
                    {Object.entries(draftCfg).map(([k, v]) => (
                      <div key={k}>
                        <label className="field-label">{k}</label>
                        <input
                          className="input"
                          type={k.includes("token") || k.includes("key") ? "password" : "text"}
                          value={v || ""}
                          onChange={(e) => updateField(k, e.target.value)}
                          placeholder={
                            n.notifier_id === "bark" && k === "device_key"
                              ? t("plugins.barkKeyPlaceholder")
                              : k === "webhook_url"
                              ? t("plugins.multiWebhookPlaceholder")
                              : n.notifier_id === "telegram" && k === "chat_id"
                              ? t("plugins.multiChatIdPlaceholder")
                              : t("plugins.fillField", { field: k })
                          }
                        />
                      </div>
                    ))}
                    <button
                      className="btn btn-sm"
                      onClick={async () => {
                        try {
                          await api.updateNotifier(n.notifier_id, { config: draftCfg });
                          await onRefreshAll();
                          onToast(t("plugins.toastNotifierSaved", { name: displayName }));
                        } catch (err) {
                          onToast(t("plugins.toastNotifierSaveFailed", { name: displayName, err: String(err) }));
                        }
                      }}
                    >
                      {t("plugins.saveConfig")}
                    </button>
                  </div>
                )}
                <div style={{ fontSize: 11, color: "var(--text-muted)" }}>
                  {t("plugins.pushRuleHint", { min: n.min_impact })}
                </div>
              </div>
            );
          })}
        </div>
      )}

      {/* Tab 4: Dual-Tier Model Router */}
      {subTab === "providers" && effectiveProv && (
        <div className="card" style={{ maxWidth: 760 }}>
          <h3 style={{ margin: "0 0 6px" }}>{t("plugins.providersTitle")}</h3>
          <p style={{ fontSize: 12, color: "var(--text-secondary)", margin: "0 0 10px" }}>
            {t("plugins.providersDesc")}
          </p>
          <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap", marginBottom: 14 }}>
            <span style={{ fontSize: 11.5, color: "var(--text-muted)" }}>{t("plugins.presetsLabel")}</span>
            <button
              className="btn btn-sm"
              onClick={() =>
                applyProviderPreset("DeepSeek", "https://api.deepseek.com/v1", "deepseek-chat", "deepseek-reasoner")
              }
            >
              DeepSeek
            </button>
            <button
              className="btn btn-sm"
              onClick={() =>
                applyProviderPreset("OpenAI", "https://api.openai.com/v1", "gpt-4o-mini", "gpt-4o")
              }
            >
              OpenAI
            </button>
            <button
              className="btn btn-sm"
              onClick={() =>
                applyProviderPreset(
                  "Gemini",
                  "https://generativelanguage.googleapis.com/v1beta/openai",
                  "gemini-4-hydrogen",
                  "gemini-4-neon"
                )
              }
            >
              Gemini
            </button>
            <button
              className="btn btn-sm"
              onClick={() =>
                applyProviderPreset("Ollama", "http://127.0.0.1:11434/v1", "qwen2.5:7b", "qwen2.5:14b", true)
              }
            >
              Ollama (Local)
            </button>
          </div>
          {(["fast_model", "reasoning_model", "embedding_model"] as const).map((tierKey) => {
            const label = t(`plugins.tier.${tierKey}`);
            const tier = effectiveProv[tierKey];
            const patchTier = (p: Partial<typeof tier>) => {
              setProvDirty(true);
              setProvDraft({ ...effectiveProv, [tierKey]: { ...tier, ...p } });
            };
            return (
              <div key={tierKey} style={{ padding: 12, border: "1px solid var(--border)", borderRadius: 8, marginBottom: 10, background: "var(--bg-canvas)" }}>
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 8 }}>
                  <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                    <strong style={{ fontSize: 12.5 }}>{label}</strong>
                    <span className={`pill ${tier.api_key_configured ? "green" : "amber"}`}>
                      {tier.api_key_configured ? t("plugins.statusConfigured") : t("plugins.statusUnconfigured")}
                    </span>
                  </div>
                  <button
                    className="btn btn-sm"
                    onClick={async () => {
                      if (provDirty) {
                        onToast(t("plugins.toastProvSaveFirst"));
                        return;
                      }
                      try {
                        const r = await api.testProvider(tierKey);
                        onToast(r.message);
                      } catch (err) {
                        onToast(t("plugins.toastProvTestFailed", { err: String(err) }));
                      }
                    }}
                  >
                    {t("plugins.testConn")}
                  </button>
                </div>
                <div className="grid-2" style={{ marginBottom: 6 }}>
                  <div>
                    <label className="field-label">Base URL</label>
                    <input className="input" value={tier.base_url} onChange={(e) => patchTier({ base_url: e.target.value })} placeholder="https://api.deepseek.com/v1" />
                  </div>
                  <div>
                    <label className="field-label">{t("plugins.modelName")}</label>
                    <input className="input" value={tier.model} onChange={(e) => patchTier({ model: e.target.value })} />
                  </div>
                </div>
                <div>
                  <label className="field-label">API Key</label>
                  <input className="input" type="password" value={tier.api_key} onChange={(e) => patchTier({ api_key: e.target.value })} placeholder="sk-... (leave empty for local Ollama)" />
                </div>
              </div>
            );
          })}
          <div style={{ margin: "4px 0 12px", padding: "10px 12px", border: "1px solid var(--border)", borderRadius: 8, background: "var(--bg-canvas)" }}>
            <label style={{ display: "inline-flex", alignItems: "center", gap: 7, fontSize: 12.5, fontWeight: 600, cursor: "pointer" }}>
              <input
                type="checkbox"
                checked={Boolean(effectiveProv.auto_l2_score)}
                onChange={(e) => {
                  setProvDirty(true);
                  setProvDraft({
                    ...effectiveProv,
                    auto_l2_score: e.target.checked,
                  });
                }}
              />
              {t("plugins.autoL2Score")}
            </label>
            <div style={{ fontSize: 11.5, color: "var(--text-muted)", marginTop: 4, paddingLeft: 21 }}>
              {t("plugins.autoL2ScoreHint")}
            </div>
          </div>
          <button className="btn btn-primary" onClick={handleSaveProviders}>
            {t("plugins.saveProviders")}
          </button>

          {/* Optional Langfuse Observability */}
          <div style={{ marginTop: 16, padding: 12, border: "1px solid var(--border)", borderRadius: 8, background: "var(--bg-canvas)" }}>
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, flexWrap: "wrap", marginBottom: 6 }}>
              <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                <strong style={{ fontSize: 12.5 }}>{t("plugins.lfTitle")}</strong>
                <span className={`pill ${langfuse?.status?.active ? "green" : ""}`}>
                  {langfuse?.status?.active ? t("plugins.lfActive") : t("plugins.lfDisabled")}
                </span>
                <span className="pill tabular">
                  {t("plugins.lfTraces", { count: langfuse?.status?.traces_emitted ?? 0 })}
                </span>
              </div>
              <button
                type="button"
                className="btn btn-sm"
                disabled={lfBusy}
                onClick={() => void handleTestLangfuse()}
              >
                {t("plugins.testConn")}
              </button>
            </div>
            <p style={{ fontSize: 11.5, color: "var(--text-muted)", margin: "0 0 10px" }}>
              {t("plugins.lfDesc")}
            </p>
            <label style={{ display: "inline-flex", alignItems: "center", gap: 6, fontSize: 12, marginBottom: 8, cursor: "pointer" }}>
              <input
                type="checkbox"
                checked={lfEnabled}
                onChange={(e) => {
                  setLfEnabled(e.target.checked);
                  setLfDirty(true);
                }}
              />
              {t("plugins.lfEnable")}
            </label>
            <div className="grid-2" style={{ marginBottom: 8 }}>
              <div>
                <label className="field-label">{t("plugins.lfHost")}</label>
                <input
                  className="input"
                  value={lfHost}
                  onChange={(e) => {
                    setLfHost(e.target.value);
                    setLfDirty(true);
                  }}
                  placeholder="https://cloud.langfuse.com"
                />
              </div>
              <div>
                <label className="field-label">{t("plugins.lfEnv")}</label>
                <input
                  className="input"
                  value={lfEnv}
                  onChange={(e) => {
                    setLfEnv(e.target.value);
                    setLfDirty(true);
                  }}
                  placeholder="local"
                />
              </div>
            </div>
            <div className="grid-2" style={{ marginBottom: 8 }}>
              <div>
                <label className="field-label">{t("plugins.lfPublicKey")}</label>
                <input
                  className="input"
                  value={lfPubKey}
                  onChange={(e) => {
                    setLfPubKey(e.target.value);
                    setLfDirty(true);
                  }}
                  placeholder="pk-lf-..."
                />
              </div>
              <div>
                <label className="field-label">{t("plugins.lfSecretKey")}</label>
                <input
                  className="input"
                  type="password"
                  value={lfSecKey}
                  onChange={(e) => {
                    setLfSecKey(e.target.value);
                    setLfDirty(true);
                  }}
                  placeholder="sk-lf-..."
                />
              </div>
            </div>
            {langfuse?.status?.last_error && (
              <div style={{ fontSize: 11, color: "var(--accent-crimson)", marginBottom: 8 }}>
                {langfuse.status.last_error}
              </div>
            )}
            <button
              type="button"
              className="btn btn-sm btn-primary"
              disabled={lfBusy}
              onClick={() => void handleSaveLangfuse()}
            >
              {t("plugins.lfSave")}
            </button>
          </div>
        </div>
      )}

      {/* Tab 5: External MCP Servers (One-Click Catalog + Custom Modal) */}
      {subTab === "mcp" && (() => {
        const catItems: Array<{ id: typeof mcpCat; label: string }> = [
          { id: "all", label: t("plugins.mcpCatAll") },
          { id: "search_web", label: t("plugins.mcpCatSearch") },
          { id: "docs_notes", label: t("plugins.mcpCatDocs") },
          { id: "browser_dev", label: t("plugins.mcpCatBrowser") },
          { id: "communication", label: t("plugins.mcpCatComm") },
        ];
        const filteredPresets =
          mcpCat === "all" ? mcpPresets : mcpPresets.filter((p) => p.category === mcpCat);
        return (
          <div>
            {/* Header */}
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-start", gap: 12, flexWrap: "wrap", marginBottom: 14 }}>
              <div>
                <strong style={{ fontSize: 14 }}>{t("plugins.mcpTitle")}</strong>
                <p style={{ fontSize: 11.5, color: "var(--text-muted)", margin: "3px 0 0" }}>
                  {t("plugins.mcpSubtitle")}
                </p>
              </div>
              <div style={{ display: "flex", gap: 6, flexShrink: 0 }}>
                <button
                  type="button"
                  className="btn btn-sm"
                  onClick={() => {
                    resetMcpForm();
                    setCustomJsonMode(true);
                    setCustomModalOpen(true);
                  }}
                >
                  {t("plugins.mcpPasteJson")}
                </button>
                <button
                  type="button"
                  className="btn btn-sm btn-primary"
                  onClick={() => {
                    resetMcpForm();
                    setCustomJsonMode(false);
                    setCustomModalOpen(true);
                  }}
                >
                  <Plus size={12} /> {t("plugins.mcpAddCustom")}
                </button>
              </div>
            </div>

            {/* Installed Servers */}
            {mcpServers.length === 0 ? (
              <div className="card" style={{ color: "var(--text-muted)", fontSize: 12, marginBottom: 16 }}>
                {t("plugins.mcpEmpty")}
              </div>
            ) : (
              <div style={{ marginBottom: 18 }}>
                {mcpServers.map((s) => {
                  const expanded = mcpExpandedId === s.server_id;
                  return (
                    <div key={s.server_id} className="card">
                      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-start", gap: 8 }}>
                        <div style={{ minWidth: 0 }}>
                          <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                            <strong>{s.name}</strong>
                            <span className="pill">{s.transport}</span>
                            <span className={`pill ${s.approval_mode === "auto" ? "green" : "amber"}`}>
                              {s.approval_mode === "auto" ? t("plugins.mcpBadgeAuto") : t("plugins.mcpBadgeConfirm")}
                            </span>
                            <span className="pill tabular">{t("plugins.mcpToolsCount", { count: s.tool_count })}</span>
                          </div>
                          {s.description && (
                            <div style={{ fontSize: 11.5, color: "var(--text-secondary)", marginTop: 4 }}>{s.description}</div>
                          )}
                          <div style={{ fontSize: 11, color: "var(--text-muted)", marginTop: 4, fontFamily: "monospace", wordBreak: "break-all" }}>
                            {s.transport === "stdio" ? `${s.command} ${(s.args || []).join(" ")}`.trim() : s.url}
                          </div>
                        </div>
                        <label style={{ display: "flex", alignItems: "center", gap: 4, fontSize: 11.5, cursor: "pointer", flexShrink: 0 }}>
                          <input
                            type="checkbox"
                            checked={s.enabled}
                            onChange={async (e) => {
                              await api.updateMcpServer(s.server_id, { enabled: e.target.checked });
                              await onRefreshAll();
                            }}
                          />
                          {s.enabled ? t("plugins.running") : t("plugins.stopped")}
                        </label>
                      </div>
                      <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap", marginTop: 8 }}>
                        <button
                          className="btn btn-sm"
                          disabled={mcpBusyId === s.server_id}
                          onClick={async () => {
                            setMcpBusyId(s.server_id);
                            try {
                              const r = await api.testMcpServer(s.server_id);
                              await onRefreshAll();
                              onToast(r.message);
                            } catch (err) {
                              onToast(String(err));
                            } finally {
                              setMcpBusyId(null);
                            }
                          }}
                        >
                          <RefreshCw size={11} />
                          {mcpBusyId === s.server_id ? t("plugins.mcpTesting") : t("plugins.mcpTestSync")}
                        </button>
                        <button
                          className="btn btn-sm"
                          onClick={async () => {
                            const nextMode = s.approval_mode === "auto" ? "confirm" : "auto";
                            await api.updateMcpServer(s.server_id, { approval_mode: nextMode });
                            await onRefreshAll();
                          }}
                        >
                          {s.approval_mode === "auto" ? t("plugins.mcpBadgeConfirm") : t("plugins.mcpBadgeAuto")}
                        </button>
                        <button
                          className="btn btn-sm"
                          onClick={() => {
                            loadMcpToForm(s);
                            setCustomJsonMode(false);
                            setCustomModalOpen(true);
                          }}
                        >
                          {t("plugins.edit")}
                        </button>
                        {s.tools.length > 0 && (
                          <button
                            className="btn btn-ghost btn-sm"
                            onClick={() => setMcpExpandedId(expanded ? null : s.server_id)}
                          >
                            {t("plugins.mcpToggleTools", { count: s.tools.length })}
                          </button>
                        )}
                        <button
                          className="btn btn-danger btn-sm"
                          onClick={async () => {
                            await api.deleteMcpServer(s.server_id);
                            if (mcpEditingId === s.server_id) resetMcpForm();
                            await onRefreshAll();
                            onToast(t("plugins.mcpToastDeleted", { name: s.name }));
                          }}
                        >
                          <Trash2 size={11} />
                        </button>
                      </div>
                      {expanded && s.tools.length > 0 && (
                        <div style={{ marginTop: 8, paddingTop: 8, borderTop: "1px dashed var(--border)" }}>
                          {s.tools.map((tl) => (
                            <div key={tl.full_name} style={{ fontSize: 11.2, marginBottom: 5 }}>
                              <code style={{ fontWeight: 600 }}>{tl.full_name}</code>
                              {tl.description && (
                                <span style={{ color: "var(--text-secondary)", marginLeft: 6 }}>{tl.description}</span>
                              )}
                            </div>
                          ))}
                        </div>
                      )}
                    </div>
                  );
                })}
              </div>
            )}

            {/* One-Click MCP Preset Catalog */}
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, flexWrap: "wrap", marginBottom: 10 }}>
              <strong style={{ fontSize: 13.5 }}>{t("plugins.mcpCatalogTitle")}</strong>
              <div style={{ display: "flex", gap: 5, flexWrap: "wrap" }}>
                {catItems.map((c) => (
                  <button
                    key={c.id}
                    type="button"
                    className={`filter-chip ${mcpCat === c.id ? "active" : ""}`}
                    onClick={() => setMcpCat(c.id)}
                  >
                    {c.label}
                  </button>
                ))}
              </div>
            </div>

            <div className="grid-3" style={{ gap: 10 }}>
              {filteredPresets.map((p) => {
                const title = locale === "zh" ? p.display_name_zh : p.display_name;
                const desc = locale === "zh" ? p.description_zh : p.description;
                const reqText = locale === "zh" ? p.requires_zh : p.requires;
                return (
                  <div
                    key={p.preset_id}
                    className="card"
                    style={{ marginBottom: 0, display: "flex", flexDirection: "column", justifyContent: "space-between", gap: 10 }}
                  >
                    <div>
                      <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8, marginBottom: 6 }}>
                        <div style={{ display: "flex", alignItems: "center", gap: 8, minWidth: 0 }}>
                          <span
                            style={{
                              width: 28,
                              height: 28,
                              borderRadius: 7,
                              background: p.brand_color,
                              color: "#fff",
                              fontSize: 11,
                              fontWeight: 700,
                              display: "inline-flex",
                              alignItems: "center",
                              justifyContent: "center",
                              flexShrink: 0,
                            }}
                          >
                            {p.brand_abbr}
                          </span>
                          <div style={{ minWidth: 0 }}>
                            <div style={{ fontWeight: 600, fontSize: 12.8, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                              {title}
                            </div>
                            <div style={{ fontSize: 10.5, color: "var(--text-muted)" }}>{p.transport}</div>
                          </div>
                        </div>
                        {p.installed && <span className="pill green">{t("plugins.mcpInstalled")}</span>}
                      </div>
                      <div style={{ fontSize: 11.5, color: "var(--text-secondary)", lineHeight: 1.45, marginBottom: 6 }}>
                        {desc}
                      </div>
                      <div style={{ fontSize: 10.5, color: "var(--text-muted)" }}>{reqText}</div>
                    </div>
                    <button
                      type="button"
                      className={`btn btn-sm ${p.installed ? "" : "btn-primary"}`}
                      style={{ width: "100%" }}
                      onClick={() => openPresetDialog(p)}
                    >
                      {p.installed ? t("plugins.mcpReconfigure") : t("plugins.mcpInstall")}
                    </button>
                  </div>
                );
              })}
            </div>

            {/* Preset Install Modal */}
            {activePreset && (
              <div className="modal-backdrop" onClick={() => !presetBusy && setActivePreset(null)}>
                <div className="modal-card" onClick={(e) => e.stopPropagation()}>
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, marginBottom: 8 }}>
                    <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                      <span
                        style={{
                          width: 28,
                          height: 28,
                          borderRadius: 7,
                          background: activePreset.brand_color,
                          color: "#fff",
                          fontSize: 11,
                          fontWeight: 700,
                          display: "inline-flex",
                          alignItems: "center",
                          justifyContent: "center",
                        }}
                      >
                        {activePreset.brand_abbr}
                      </span>
                      <h3 style={{ margin: 0, fontSize: 15 }}>
                        {locale === "zh" ? activePreset.display_name_zh : activePreset.display_name}
                      </h3>
                    </div>
                    <button className="btn btn-sm" disabled={presetBusy} onClick={() => setActivePreset(null)}>
                      {t("wb.cancel")}
                    </button>
                  </div>
                  <p style={{ fontSize: 12, color: "var(--text-secondary)", margin: "0 0 10px" }}>
                    {locale === "zh" ? activePreset.description_zh : activePreset.description}
                    {activePreset.docs_url && (
                      <>
                        {" · "}
                        <a href={activePreset.docs_url} target="_blank" rel="noopener noreferrer" style={{ color: "#0b57d0" }}>
                          {t("plugins.mcpDocsLink")} ↗
                        </a>
                      </>
                    )}
                  </p>
                  {activePreset.fields.length === 0 ? (
                    <div style={{ fontSize: 12, color: "var(--accent-emerald)", background: "var(--accent-emerald-bg)", padding: "8px 10px", borderRadius: 8, marginBottom: 12 }}>
                      {t("plugins.mcpNoFieldsHint")}
                    </div>
                  ) : (
                    activePreset.fields.map((f) => (
                      <div key={f.name} style={{ marginBottom: 10 }}>
                        <label className="field-label">
                          {locale === "zh" ? f.label_zh : f.label}
                          {f.required ? " *" : ""}
                        </label>
                        <input
                          className="input"
                          type={f.secret ? "password" : "text"}
                          placeholder={f.placeholder}
                          value={presetValues[f.name] ?? ""}
                          onChange={(e) => setPresetValues((prev) => ({ ...prev, [f.name]: e.target.value }))}
                        />
                        {(locale === "zh" ? f.help_text_zh : f.help_text) && (
                          <div style={{ fontSize: 10.8, color: "var(--text-muted)", marginTop: 3 }}>
                            {locale === "zh" ? f.help_text_zh : f.help_text}
                          </div>
                        )}
                      </div>
                    ))
                  )}
                  <div style={{ marginBottom: 14 }}>
                    <label className="field-label">{t("plugins.mcpApprovalLabel")}</label>
                    <select
                      className="select"
                      value={presetApproval}
                      onChange={(e) => setPresetApproval(e.target.value as "auto" | "confirm")}
                    >
                      <option value="confirm">{t("plugins.mcpApprovalConfirmOpt")}</option>
                      <option value="auto">{t("plugins.mcpApprovalAutoOpt")}</option>
                    </select>
                  </div>
                  <button
                    type="button"
                    className="btn btn-primary"
                    style={{ width: "100%" }}
                    disabled={presetBusy}
                    onClick={() => void handleInstallPreset()}
                  >
                    {presetBusy ? t("plugins.mcpInstalling") : t("plugins.mcpInstallSyncBtn")}
                  </button>
                </div>
              </div>
            )}

            {/* Custom MCP / JSON Import Modal */}
            {customModalOpen && (
              <div className="modal-backdrop" onClick={() => setCustomModalOpen(false)}>
                <div className="modal-card" onClick={(e) => e.stopPropagation()}>
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, marginBottom: 12 }}>
                    <h3 style={{ margin: 0, fontSize: 15 }}>
                      {customJsonMode
                        ? t("plugins.mcpImportTitle")
                        : mcpEditingId
                        ? t("plugins.mcpFormEdit", { id: mcpEditingId })
                        : t("plugins.mcpFormNew")}
                    </h3>
                    <div style={{ display: "flex", gap: 6 }}>
                      <button
                        type="button"
                        className="btn btn-sm"
                        onClick={() => setCustomJsonMode((v) => !v)}
                      >
                        {customJsonMode ? t("plugins.mcpSwitchToForm") : t("plugins.mcpPasteJson")}
                      </button>
                      <button className="btn btn-sm" onClick={() => setCustomModalOpen(false)}>
                        {t("wb.cancel")}
                      </button>
                    </div>
                  </div>
                  {customJsonMode ? (
                    <>
                      <textarea
                        className="textarea"
                        style={{ fontFamily: "monospace", minHeight: 140, marginBottom: 10 }}
                        placeholder='{"mcpServers":{"filesystem":{"command":"npx","args":["-y","@modelcontextprotocol/server-filesystem","/tmp"]}}}'
                        value={mcpImportText}
                        onChange={(e) => setMcpImportText(e.target.value)}
                      />
                      <button className="btn btn-primary" style={{ width: "100%" }} onClick={() => void handleImportMcpJson()}>
                        {t("plugins.mcpImportBtn")}
                      </button>
                    </>
                  ) : (
                    <>
                      <div className="grid-2" style={{ marginBottom: 8 }}>
                        <div>
                          <label className="field-label">{t("plugins.mcpNameLabel")}</label>
                          <input
                            className="input"
                            value={mcpName}
                            onChange={(e) => setMcpName(e.target.value)}
                            placeholder={t("plugins.mcpNamePlaceholder")}
                          />
                        </div>
                        <div>
                          <label className="field-label">{t("plugins.mcpTransportLabel")}</label>
                          <select
                            className="select"
                            value={mcpTransport}
                            onChange={(e) => setMcpTransport(e.target.value as "stdio" | "http" | "sse")}
                          >
                            <option value="stdio">stdio (local command)</option>
                            <option value="http">http (Streamable HTTP)</option>
                            <option value="sse">sse (Legacy SSE)</option>
                          </select>
                        </div>
                      </div>
                      {mcpTransport === "stdio" ? (
                        <>
                          <div style={{ marginBottom: 8 }}>
                            <label className="field-label">{t("plugins.mcpCommandLabel")}</label>
                            <input
                              className="input"
                              style={{ fontFamily: "monospace" }}
                              value={mcpCommand}
                              onChange={(e) => setMcpCommand(e.target.value)}
                              placeholder={t("plugins.mcpCommandPlaceholder")}
                            />
                          </div>
                          <div style={{ marginBottom: 8 }}>
                            <label className="field-label">{t("plugins.mcpArgsLabel")}</label>
                            <input
                              className="input"
                              style={{ fontFamily: "monospace" }}
                              value={mcpArgs}
                              onChange={(e) => setMcpArgs(e.target.value)}
                              placeholder={t("plugins.mcpArgsPlaceholder")}
                            />
                          </div>
                        </>
                      ) : (
                        <div style={{ marginBottom: 8 }}>
                          <label className="field-label">{t("plugins.mcpUrlLabel")}</label>
                          <input
                            className="input"
                            style={{ fontFamily: "monospace" }}
                            value={mcpUrl}
                            onChange={(e) => setMcpUrl(e.target.value)}
                            placeholder={t("plugins.mcpUrlPlaceholder")}
                          />
                        </div>
                      )}
                      <div style={{ marginBottom: 8 }}>
                        <label className="field-label">{t("plugins.mcpApprovalLabel")}</label>
                        <select
                          className="select"
                          value={mcpApproval}
                          onChange={(e) => setMcpApproval(e.target.value as "auto" | "confirm")}
                        >
                          <option value="confirm">{t("plugins.mcpApprovalConfirmOpt")}</option>
                          <option value="auto">{t("plugins.mcpApprovalAutoOpt")}</option>
                        </select>
                      </div>
                      <div style={{ marginBottom: 8 }}>
                        <label className="field-label">{t("plugins.mcpDescLabel")}</label>
                        <input
                          className="input"
                          value={mcpDesc}
                          onChange={(e) => setMcpDesc(e.target.value)}
                          placeholder={t("plugins.mcpDescPlaceholder")}
                        />
                      </div>
                      <div style={{ marginBottom: 12 }}>
                        <label className="field-label">
                          {mcpTransport === "stdio" ? t("plugins.mcpEnvLabel") : t("plugins.mcpHeadersLabel")}
                        </label>
                        <textarea
                          className="textarea"
                          style={{ fontFamily: "monospace", minHeight: 54 }}
                          value={mcpTransport === "stdio" ? mcpEnvText : mcpHeadersText}
                          onChange={(e) =>
                            mcpTransport === "stdio" ? setMcpEnvText(e.target.value) : setMcpHeadersText(e.target.value)
                          }
                        />
                      </div>
                      <button className="btn btn-primary" style={{ width: "100%" }} onClick={() => void handleSaveMcp()}>
                        {t("plugins.mcpSaveBtn")}
                      </button>
                    </>
                  )}
                </div>
              </div>
            )}
          </div>
        );
      })()}
    </div>
  );
}

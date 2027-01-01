import { useEffect, useMemo, useState } from "react";
import { Bell, Calendar, RefreshCw, Sparkles } from "lucide-react";
import { api } from "../api/client";
import { localizeMacro, useI18n } from "../i18n";
import type { CalendarRelease, MacroSubscription } from "../types";

interface Props {
  macros: MacroSubscription[];
  calendar?: CalendarRelease[];
  onRefreshAll: () => Promise<void>;
  onToast: (msg: string) => void;
}

const CATEGORY_KEYS: Array<"monetary" | "inflation_labor" | "growth_cross"> = [
  "monetary",
  "inflation_labor",
  "growth_cross",
];

function formatWithUnit(value: string, unit: string): string {
  const v = (value || "").trim();
  if (!v) return "—";
  if (!unit) return v;
  return v.toLowerCase().endsWith(unit.toLowerCase()) ? v : `${v}${unit}`;
}

function formatReleaseTime(iso: string): string {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso.slice(5, 16).replace("T", " ");
  const mm = String(d.getMonth() + 1).padStart(2, "0");
  const dd = String(d.getDate()).padStart(2, "0");
  const hh = String(d.getHours()).padStart(2, "0");
  const mi = String(d.getMinutes()).padStart(2, "0");
  return `${mm}-${dd} ${hh}:${mi}`;
}

export function MacroView({ macros, calendar = [], onRefreshAll, onToast }: Props) {
  const { locale, t } = useI18n();
  const [busyId, setBusyId] = useState<string | null>(null);
  const [syncing, setSyncing] = useState(false);
  const [filterMode, setFilterMode] = useState<"all" | "subscribed">(() => {
    try {
      const saved = window.localStorage.getItem("wombat_macro_filter");
      if (saved === "all" || saved === "subscribed") return saved;
    } catch {
      // ignore storage errors
    }
    return "all";
  });

  useEffect(() => {
    try {
      window.localStorage.setItem("wombat_macro_filter", filterMode);
    } catch {
      // ignore storage errors
    }
  }, [filterMode]);

  // Keep only true macro categories (company filings live in Workbench news/SEC feed)
  const macroItems = useMemo(
    () => macros.filter((m) => m.category !== "filings_institutional"),
    [macros]
  );
  const subscribedCount = useMemo(
    () => macroItems.filter((m) => m.enabled).length,
    [macroItems]
  );
  const visibleItems = useMemo(
    () => (filterMode === "subscribed" ? macroItems.filter((m) => m.enabled) : macroItems),
    [macroItems, filterMode]
  );

  const upcomingReleases = useMemo(() => {
    const cutoffMs = Date.now() - 15 * 60 * 1000;
    return calendar
      .filter((ev) => {
        const ts = new Date(ev.release_at).getTime();
        return !Number.isNaN(ts) && ts >= cutoffMs;
      })
      .slice(0, 6);
  }, [calendar]);

  function isUpcomingIso(iso: string | null | undefined): boolean {
    if (!iso) return false;
    const ts = new Date(iso).getTime();
    return !Number.isNaN(ts) && ts >= Date.now() - 15 * 60 * 1000;
  }

  async function toggleSub(m: MacroSubscription) {
    const loc = localizeMacro(locale, m);
    try {
      await api.updateMacro(m.macro_id, { enabled: !m.enabled });
      await onRefreshAll();
      onToast(t(!m.enabled ? "macro.toastToggledOn" : "macro.toastToggledOff", { name: loc.name }));
    } catch (err) {
      onToast(t("macro.toastUpdateFailed", { err: String(err) }));
    }
  }

  async function handleSync() {
    setSyncing(true);
    try {
      const res = await api.syncFred();
      await onRefreshAll();
      const warn =
        res.warnings.length > 0
          ? t("toast.scanWarnSuffix", { count: res.warnings.length, first: res.warnings[0] })
          : "";
      onToast(
        t("macro.toastFredSynced", {
          count: res.updated,
          cal: res.calendar_events ?? 0,
          warn,
        })
      );
    } catch (err) {
      onToast(t("macro.toastFredFailed", { err: String(err) }));
    } finally {
      setSyncing(false);
    }
  }

  async function handleAnalyze(m: MacroSubscription) {
    const loc = localizeMacro(locale, m);
    setBusyId(m.macro_id);
    try {
      await api.triggerMacro(m.macro_id, m.actual_value || undefined);
      await onRefreshAll();
      onToast(t("macro.toastTriggered", { name: loc.name }));
    } catch (err) {
      onToast(t("macro.toastTriggerFailed", { err: String(err) }));
    } finally {
      setBusyId(null);
    }
  }

  return (
    <div className="page-scroll">
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 12, flexWrap: "wrap", marginBottom: 16 }}>
        <div>
          <h2 style={{ margin: 0, fontSize: 18, fontWeight: 650 }}>{t("macro.title")}</h2>
          <p style={{ margin: "4px 0 0", color: "var(--text-secondary)", fontSize: 12.5 }}>
            {t("macro.subtitle", { count: subscribedCount })}
          </p>
        </div>
        <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
          <div className="nav-tabs">
            <button
              className={`nav-tab ${filterMode === "all" ? "active" : ""}`}
              onClick={() => setFilterMode("all")}
            >
              {t("macro.filterAll", { count: macroItems.length })}
            </button>
            <button
              className={`nav-tab ${filterMode === "subscribed" ? "active" : ""}`}
              onClick={() => setFilterMode("subscribed")}
            >
              {t("macro.filterSubscribed", { count: subscribedCount })}
            </button>
          </div>
          <button className="btn btn-primary" disabled={syncing} onClick={handleSync}>
            <RefreshCw size={13} /> {syncing ? t("macro.syncingFred") : t("macro.syncFredBtn")}
          </button>
        </div>
      </div>

      {/* Upcoming Economic Releases Strip */}
      {upcomingReleases.length > 0 && (
        <section className="card" style={{ marginBottom: 18 }}>
          <div style={{ display: "flex", alignItems: "center", gap: 6, marginBottom: 10 }}>
            <Calendar size={14} />
            <strong style={{ fontSize: 13 }}>{t("macro.upcomingTitle")}</strong>
          </div>
          <div className="grid-3">
            {upcomingReleases.map((ev) => (
              <div
                key={`${ev.title}-${ev.release_at}`}
                style={{
                  border: "1px solid var(--border)",
                  borderRadius: 8,
                  padding: "8px 10px",
                  background: "var(--bg-canvas)",
                }}
              >
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 6, marginBottom: 4 }}>
                  <span className="tabular" style={{ fontSize: 11, color: "var(--text-muted)" }}>
                    {formatReleaseTime(ev.release_at)}
                  </span>
                  <span className={`pill ${ev.impact === "High" ? "amber" : ""}`} style={{ fontSize: 10, padding: "1px 6px" }}>
                    {ev.impact}
                  </span>
                </div>
                <div style={{ fontSize: 12.2, fontWeight: 600, marginBottom: 4 }}>{ev.title}</div>
                <div className="tabular" style={{ fontSize: 11, color: "var(--text-secondary)", display: "flex", gap: 10 }}>
                  <span>{t("macro.consensus")} <strong>{ev.forecast || "—"}</strong></span>
                  <span>{t("macro.prev")} <strong>{ev.previous || "—"}</strong></span>
                </div>
              </div>
            ))}
          </div>
        </section>
      )}

      {CATEGORY_KEYS.map((catKey) => {
        const items = visibleItems.filter((m) => m.category === catKey);
        if (items.length === 0) return null;
        return (
          <section key={catKey} style={{ marginBottom: 22 }}>
            <div style={{ marginBottom: 8 }}>
              <h3 style={{ margin: 0, fontSize: 14, fontWeight: 650 }}>{t(`macro.cat.${catKey}.title`)}</h3>
              <span style={{ fontSize: 11.5, color: "var(--text-muted)" }}>{t(`macro.cat.${catKey}.desc`)}</span>
            </div>
            <div className="grid-2">
              {items.map((m) => {
                const loc = localizeMacro(locale, m);
                return (
                  <div key={m.macro_id} className="card" style={{ marginBottom: 0 }}>
                    <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-start", gap: 10 }}>
                      <div>
                        <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                          <strong style={{ fontSize: 13 }}>{loc.name}</strong>
                          <span className={`pill ${m.importance === "critical" ? "amber" : ""}`}>
                            {loc.frequency}
                          </span>
                          {m.fred_series && <span className="pill">FRED:{m.fred_series}</span>}
                        </div>
                        <p style={{ margin: "5px 0 8px", fontSize: 11.8, color: "var(--text-secondary)" }}>
                          {loc.notes}
                        </p>
                      </div>
                      <button
                        className={`btn btn-sm ${m.enabled ? "btn-emerald" : ""}`}
                        onClick={() => toggleSub(m)}
                        style={{ flexShrink: 0 }}
                      >
                        <Bell size={11} /> {m.enabled ? t("macro.subscribed") : t("macro.subscribe")}
                      </button>
                    </div>

                    <div
                      style={{
                        display: "flex",
                        gap: 14,
                        flexWrap: "wrap",
                        fontSize: 11.5,
                        color: "var(--text-secondary)",
                        marginBottom: 8,
                      }}
                      className="tabular"
                    >
                      <span>
                        {t("macro.latest")}{" "}
                        <strong style={{ color: "var(--text-primary)" }}>
                          {m.actual_value ? formatWithUnit(m.actual_value, m.unit) : t("macro.pending")}
                        </strong>
                      </span>
                      <span>
                        {t("macro.consensus")}{" "}
                        <strong>{formatWithUnit(m.consensus_value, m.unit)}</strong>
                      </span>
                      <span>
                        {t("macro.prev")}{" "}
                        <strong>{formatWithUnit(m.previous_value, m.unit)}</strong>
                      </span>
                      {m.next_release_at && isUpcomingIso(m.next_release_at) && (
                        <span>
                          {t("macro.next")}{" "}
                          <strong>{formatReleaseTime(m.next_release_at)}</strong>
                        </span>
                      )}
                    </div>

                    <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
                      <div style={{ display: "flex", gap: 4, flexWrap: "wrap" }}>
                        {m.sensitivity_symbols.map((s) => (
                          <span key={s} className="pill">{s}</span>
                        ))}
                      </div>
                      <button
                        className="btn btn-sm"
                        disabled={busyId === m.macro_id}
                        onClick={() => handleAnalyze(m)}
                      >
                        <Sparkles size={11} />{" "}
                        {busyId === m.macro_id ? t("macro.analyzingBtn") : t("macro.analyzeBtn")}
                      </button>
                    </div>
                  </div>
                );
              })}
            </div>
          </section>
        );
      })}
    </div>
  );
}

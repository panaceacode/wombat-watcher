import React, { useState } from "react";
import { Plus, RefreshCw, Search, Trash2 } from "lucide-react";
import { api } from "../api/client";
import { useI18n } from "../i18n";
import { formatLocalDate } from "../utils/time";
import type { ActionEntry, BehaviorInsight, ThoughtNote, TickerProfile } from "../types";

interface Props {
  notes: ThoughtNote[];
  actions: ActionEntry[];
  insights: BehaviorInsight[];
  tickers?: TickerProfile[];
  onRefreshAll: () => Promise<void>;
  onToast: (msg: string) => void;
}

export function JournalView({ notes, actions, insights, tickers = [], onRefreshAll, onToast }: Props) {
  const { t } = useI18n();
  const [query, setQuery] = useState("");
  const [hits, setHits] = useState<{ doc_id: string; doc_type: string; symbol: string; title: string; snippet: string }[]>([]);
  const [searched, setSearched] = useState(false);
  const [busyMirror, setBusyMirror] = useState(false);
  const [confirmUndoId, setConfirmUndoId] = useState<string | null>(null);
  const [addingNote, setAddingNote] = useState(false);
  const [noteSym, setNoteSym] = useState("");
  const [noteTitle, setNoteTitle] = useState("");
  const [noteContent, setNoteContent] = useState("");
  const [savingNote, setSavingNote] = useState(false);
  const [confirmDeleteNoteId, setConfirmDeleteNoteId] = useState<string | null>(null);

  async function handleSaveNote(e: React.FormEvent) {
    e.preventDefault();
    if (!noteContent.trim() || savingNote) return;
    setSavingNote(true);
    try {
      await api.createNote({
        symbol: noteSym || undefined,
        title: noteTitle.trim() || (noteSym ? `${noteSym} Note` : "Note"),
        content: noteContent.trim(),
        tags: [],
      });
      setNoteTitle("");
      setNoteContent("");
      setNoteSym("");
      setAddingNote(false);
      await onRefreshAll();
      onToast(t("journal.toastNoteSaved"));
    } catch (err) {
      onToast(t("journal.toastNoteFailed", { err: String(err) }));
    } finally {
      setSavingNote(false);
    }
  }

  async function handleDeleteNote(noteId: string) {
    try {
      await api.deleteNote(noteId);
      setConfirmDeleteNoteId(null);
      await onRefreshAll();
      onToast(t("journal.toastNoteDeleted"));
    } catch (err) {
      onToast(t("journal.toastUndoFailed", { err: String(err) }));
    }
  }

  async function handleUndoAction(actionId: string) {
    try {
      await api.deleteAction(actionId);
      setConfirmUndoId(null);
      await onRefreshAll();
      onToast(t("journal.toastActionUndone"));
    } catch (err) {
      onToast(t("journal.toastUndoFailed", { err: String(err) }));
    }
  }

  async function runSearch(e: React.FormEvent) {
    e.preventDefault();
    if (!query.trim()) {
      setHits([]);
      setSearched(false);
      return;
    }
    try {
      const res = await api.searchHistory(query.trim());
      setHits(res);
      setSearched(true);
    } catch (err) {
      onToast(t("journal.toastSearchFailed", { err: String(err) }));
    }
  }

  async function rebuildMirror() {
    setBusyMirror(true);
    try {
      await api.generateBehaviorInsights();
      await onRefreshAll();
      onToast(t("journal.toastMirrorDone"));
    } catch (err) {
      onToast(t("journal.toastMirrorFailed", { err: String(err) }));
    } finally {
      setBusyMirror(false);
    }
  }

  return (
    <div className="page-scroll">
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 14 }}>
        <div>
          <h2 style={{ margin: 0, fontSize: 18, fontWeight: 650 }}>{t("journal.title")}</h2>
          <p style={{ margin: "4px 0 0", color: "var(--text-secondary)", fontSize: 12.2 }}>
            {t("journal.subtitlePrefix")}
            <strong>{t("journal.subtitleStrong")}</strong>
            {t("journal.subtitleSuffix")}
          </p>
        </div>
        <button className="btn btn-primary" disabled={busyMirror} onClick={rebuildMirror}>
          <RefreshCw size={13} /> {busyMirror ? t("journal.rebuilding") : t("journal.rebuildBtn")}
        </button>
      </div>

      {/* Unified FTS5 History Search */}
      <form onSubmit={runSearch} className="card" style={{ display: "flex", gap: 8, alignItems: "center" }}>
        <Search size={15} style={{ color: "var(--text-muted)" }} />
        <input
          className="input"
          style={{ border: "none", padding: "4px 0" }}
          placeholder={t("journal.searchPlaceholder")}
          value={query}
          onChange={(e) => {
            const val = e.target.value;
            setQuery(val);
            setSearched(false);
            if (!val.trim()) setHits([]);
          }}
        />
        <button type="submit" className="btn btn-sm">{t("journal.searchBtn")}</button>
      </form>

      {searched && hits.length === 0 && (
        <div className="card" style={{ color: "var(--text-muted)", fontSize: 12 }}>
          {t("journal.noHits")}
        </div>
      )}

      {hits.length > 0 && (
        <div className="card">
          <div style={{ fontSize: 12, fontWeight: 600, marginBottom: 8 }}>
            {t("journal.searchResults", { count: hits.length })}
          </div>
          {hits.map((h) => (
            <div key={h.doc_id} style={{ padding: "6px 0", borderBottom: "1px dashed var(--border)", fontSize: 12 }}>
              <div style={{ display: "flex", gap: 6, alignItems: "center" }}>
                <span className="pill">{h.doc_type}</span>
                {h.symbol && <span className="pill">{h.symbol}</span>}
                <strong>{h.title}</strong>
              </div>
              <div style={{ color: "var(--text-secondary)", marginTop: 2 }}>{h.snippet}</div>
            </div>
          ))}
        </div>
      )}

      {/* Behavior Mirror Insights */}
      <div className="section-label">{t("journal.insightsSection", { count: insights.length })}</div>
      <div className="grid-3" style={{ marginBottom: 18 }}>
        {insights.map((ins) => (
          <div key={ins.insight_id} className="card" style={{ marginBottom: 0 }}>
            <div style={{ marginBottom: 5 }}>
              <span
                className={`pill ${
                  ins.pattern_type === "strength" || ins.pattern_type === "discipline"
                    ? "green"
                    : ins.pattern_type === "bias"
                    ? "red"
                    : "amber"
                }`}
              >
                {ins.pattern_type}
              </span>
            </div>
            <div style={{ fontWeight: 650, fontSize: 13, marginBottom: 4 }}>{ins.title}</div>
            <div style={{ fontSize: 11.8, color: "var(--text-secondary)", marginBottom: 6 }}>{ins.evidence_summary}</div>
            <div style={{ fontSize: 11.5, color: "var(--text-primary)", borderTop: "1px dashed var(--border)", paddingTop: 6 }}>
              {t("journal.guidance", { text: ins.guidance })}
            </div>
          </div>
        ))}
      </div>

      <div className="grid-2">
        <div>
          <div className="section-label">{t("journal.actionsSection", { count: actions.length })}</div>
          {actions.map((a) => {
            const done = a.checklist.filter((c) => c.checked).length;
            return (
              <div key={a.action_id} className="card">
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 4 }}>
                  <div style={{ display: "flex", gap: 6, alignItems: "center" }}>
                    <strong className="ticker-sym">{a.symbol}</strong>
                    <span className={`pill ${a.action_type === "buy" || a.action_type === "add" ? "green" : "amber"}`}>
                      {a.action_type}
                    </span>
                    <span className="tabular" style={{ fontSize: 12 }}>
                      {t("journal.sharesAt", { shares: a.shares, price: a.price.toFixed(2) })}
                    </span>
                  </div>
                  <div style={{ display: "flex", gap: 6, alignItems: "center" }}>
                    <span className="tabular" style={{ fontSize: 11, color: "var(--text-muted)" }}>
                      {formatLocalDate(a.executed_at)}
                    </span>
                    {confirmUndoId === a.action_id ? (
                      <>
                        <button
                          className="btn btn-danger btn-sm"
                          style={{ height: 22, padding: "0 6px", fontSize: 10.5 }}
                          onClick={() => void handleUndoAction(a.action_id)}
                        >
                          {t("journal.confirmUndoAction")}
                        </button>
                        <button
                          className="btn btn-sm"
                          style={{ height: 22, padding: "0 6px", fontSize: 10.5 }}
                          onClick={() => setConfirmUndoId(null)}
                        >
                          {t("wb.cancel")}
                        </button>
                      </>
                    ) : (
                      <button
                        className="btn btn-ghost btn-sm"
                        title={t("journal.undoAction")}
                        style={{ height: 22, padding: "0 4px" }}
                        onClick={() => setConfirmUndoId(a.action_id)}
                      >
                        <Trash2 size={11} />
                      </button>
                    )}
                  </div>
                </div>
                <div style={{ fontSize: 12, color: "var(--text-secondary)", marginBottom: 4 }}>{a.rationale}</div>
                {a.checklist.length > 0 && (
                  <div style={{ fontSize: 11, color: "var(--text-muted)" }} className="tabular">
                    {t("journal.checklistDone", { done, total: a.checklist.length })}
                  </div>
                )}
              </div>
            );
          })}
        </div>

        <div>
          <div className="section-label">
            <span>{t("journal.notesSection", { count: notes.length })}</span>
            <button
              type="button"
              className={`btn btn-sm ${addingNote ? "" : "btn-primary"}`}
              style={{ height: 22, padding: "0 8px", fontSize: 10.5 }}
              onClick={() => setAddingNote((v) => !v)}
            >
              {addingNote ? t("wb.cancel") : <><Plus size={11} /> {t("journal.newNoteBtn")}</>}
            </button>
          </div>
          {addingNote && (
            <form className="card" onSubmit={handleSaveNote}>
              <div className="grid-2" style={{ gap: 8, marginBottom: 8 }}>
                <select className="select" value={noteSym} onChange={(e) => setNoteSym(e.target.value)}>
                  <option value="">{t("journal.noteTickerGeneral")}</option>
                  {tickers.map((tk) => (
                    <option key={tk.symbol} value={tk.symbol}>{tk.symbol} · {tk.name}</option>
                  ))}
                </select>
                <input
                  className="input"
                  placeholder={t("journal.noteTitlePlaceholder")}
                  value={noteTitle}
                  onChange={(e) => setNoteTitle(e.target.value)}
                />
              </div>
              <textarea
                className="textarea"
                style={{ minHeight: 72, marginBottom: 8 }}
                placeholder={t("journal.noteContentPlaceholder")}
                value={noteContent}
                onChange={(e) => setNoteContent(e.target.value)}
                required
                autoFocus
              />
              <div style={{ display: "flex", justifyContent: "flex-end", gap: 6 }}>
                <button type="button" className="btn btn-sm" onClick={() => setAddingNote(false)}>
                  {t("wb.cancel")}
                </button>
                <button type="submit" className="btn btn-primary btn-sm" disabled={savingNote}>
                  {t("journal.saveNote")}
                </button>
              </div>
            </form>
          )}
          {notes.map((n) => (
            <div key={n.note_id} className="card">
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 4 }}>
                <div style={{ display: "flex", gap: 6, alignItems: "center" }}>
                  {n.symbol && <span className="pill">{n.symbol}</span>}
                  <strong style={{ fontSize: 13 }}>{n.title}</strong>
                </div>
                <div style={{ display: "flex", gap: 6, alignItems: "center" }}>
                  <span className="tabular" style={{ fontSize: 11, color: "var(--text-muted)" }}>
                    {formatLocalDate(n.created_at)}
                  </span>
                  {confirmDeleteNoteId === n.note_id ? (
                    <>
                      <button
                        className="btn btn-danger btn-sm"
                        style={{ height: 22, padding: "0 6px", fontSize: 10.5 }}
                        onClick={() => void handleDeleteNote(n.note_id)}
                      >
                        {t("journal.confirmUndoAction")}
                      </button>
                      <button
                        className="btn btn-sm"
                        style={{ height: 22, padding: "0 6px", fontSize: 10.5 }}
                        onClick={() => setConfirmDeleteNoteId(null)}
                      >
                        {t("wb.cancel")}
                      </button>
                    </>
                  ) : (
                    <button
                      className="btn btn-ghost btn-sm"
                      style={{ height: 22, padding: "0 4px" }}
                      onClick={() => setConfirmDeleteNoteId(n.note_id)}
                    >
                      <Trash2 size={11} />
                    </button>
                  )}
                </div>
              </div>
              <div style={{ fontSize: 12, color: "var(--text-secondary)", whiteSpace: "pre-wrap" }}>{n.content}</div>
              {n.tags.length > 0 && (
                <div style={{ display: "flex", gap: 4, marginTop: 6 }}>
                  {n.tags.map((tg) => (
                    <span key={tg} className="pill">#{tg}</span>
                  ))}
                </div>
              )}
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}

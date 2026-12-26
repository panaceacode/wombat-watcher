from __future__ import annotations

import json
import math
import re
import sqlite3
import threading
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from app.harness.models import (
    ActionEntry,
    AnalysisFact,
    BehaviorInsight,
    ChatMessage,
    EntityLink,
    MacroSubscription,
    PriceTrigger,
    QueueItem,
    RawEvent,
    Signal,
    ThoughtNote,
    TickerProfile,
    TrajectoryEntry,
    ValuationResult,
    utc_now_iso,
)

from app.storage.migrator import apply_migrations, latest_schema_version

SCHEMA_VERSION = latest_schema_version()


def _safe_fts_query(raw: str) -> str:
    tokens = re.findall(r"[\w\u4e00-\u9fff]+", raw or "")
    cleaned = [t for t in tokens if len(t) >= 1][:12]
    if not cleaned:
        return ""
    return " OR ".join(f'"{t}"' for t in cleaned)


def cosine_similarity(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return dot / (na * nb)


class SQLiteStore:
    """Thread-safe SQLite store using WAL mode and FTS5 BM25 search."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._configure_pragmas()
        self._migrate()

    def _configure_pragmas(self) -> None:
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute("PRAGMA synchronous=NORMAL;")
            self._conn.execute("PRAGMA foreign_keys=ON;")
            self._conn.execute("PRAGMA busy_timeout=5000;")
            self._conn.commit()

    def _migrate(self) -> None:
        with self._lock:
            apply_migrations(self._conn)

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def get_journal_mode(self) -> str:
        with self._lock:
            row = self._conn.execute("PRAGMA journal_mode;").fetchone()
            return str(row[0]).lower() if row else ""

    def _upsert_fts(self, doc_id: str, doc_type: str, symbol: str, title: str, content: str) -> None:
        self._conn.execute("DELETE FROM search_fts WHERE doc_id = ?", (doc_id,))
        self._conn.execute(
            "INSERT INTO search_fts (doc_id, doc_type, symbol, title, content) VALUES (?, ?, ?, ?, ?)",
            (doc_id, doc_type, symbol or "", title or "", content or ""),
        )

    def _delete_fts(self, doc_id: str) -> None:
        self._conn.execute("DELETE FROM search_fts WHERE doc_id = ?", (doc_id,))

    # ---------------- Settings ----------------

    def get_setting(self, key: str, default: Any = None) -> Any:
        with self._lock:
            row = self._conn.execute(
                "SELECT value_json FROM app_settings WHERE key = ?", (key,)
            ).fetchone()
            if not row:
                return default
            try:
                return json.loads(row["value_json"])
            except json.JSONDecodeError:
                return default

    def set_setting(self, key: str, value: Any) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO app_settings (key, value_json, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json, updated_at=excluded.updated_at",
                (key, json.dumps(value, ensure_ascii=False), utc_now_iso()),
            )
            self._conn.commit()

    # ---------------- Tickers & Links ----------------

    def _row_to_ticker(self, row: sqlite3.Row) -> TickerProfile:
        return TickerProfile(
            symbol=row["symbol"],
            name=row["name"],
            status=row["status"],
            sector=row["sector"],
            category=str(row["category"] or "") if "category" in row.keys() else "",
            news_enabled=bool(row["news_enabled"]) if "news_enabled" in row.keys() else True,
            default_strategy_id=row["default_strategy_id"],
            cost_basis=row["cost_basis"],
            shares=row["shares"],
            realized_pnl=float(row["realized_pnl"] or 0.0),
            target_weight_pct=row["target_weight_pct"],
            thesis=row["thesis"],
            kill_switch=row["kill_switch"],
            metrics=json.loads(row["metrics_json"] or "{}"),
            last_price=row["last_price"],
            prev_close=row["prev_close"],
            intraday_change_pct=row["intraday_change_pct"],
            price_updated_at=row["price_updated_at"],
            updated_at=row["updated_at"],
        )

    def list_tickers(self) -> list[TickerProfile]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM tickers ORDER BY CASE status WHEN 'holding' THEN 0 ELSE 1 END, symbol ASC"
            ).fetchall()
            return [self._row_to_ticker(r) for r in rows]

    def clear_ticker_category(self, category: str) -> int:
        with self._lock:
            cur = self._conn.execute(
                "UPDATE tickers SET category = '' WHERE category = ?",
                (category.strip(),),
            )
            self._conn.commit()
            return cur.rowcount

    def get_ticker(self, symbol: str) -> TickerProfile | None:
        sym = symbol.upper().strip()
        with self._lock:
            row = self._conn.execute("SELECT * FROM tickers WHERE symbol = ?", (sym,)).fetchone()
            return self._row_to_ticker(row) if row else None

    def upsert_ticker(self, profile: TickerProfile) -> TickerProfile:
        sym = profile.symbol.upper().strip()
        now = utc_now_iso()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO tickers (
                    symbol, name, status, sector, category, news_enabled, default_strategy_id,
                    cost_basis, shares, realized_pnl, target_weight_pct, thesis, kill_switch,
                    metrics_json, last_price, prev_close, intraday_change_pct,
                    price_updated_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(symbol) DO UPDATE SET
                    name=excluded.name,
                    status=excluded.status,
                    sector=excluded.sector,
                    category=excluded.category,
                    news_enabled=excluded.news_enabled,
                    default_strategy_id=excluded.default_strategy_id,
                    cost_basis=excluded.cost_basis,
                    shares=excluded.shares,
                    realized_pnl=excluded.realized_pnl,
                    target_weight_pct=excluded.target_weight_pct,
                    thesis=excluded.thesis,
                    kill_switch=excluded.kill_switch,
                    metrics_json=excluded.metrics_json,
                    last_price=excluded.last_price,
                    prev_close=excluded.prev_close,
                    intraday_change_pct=excluded.intraday_change_pct,
                    price_updated_at=excluded.price_updated_at,
                    updated_at=excluded.updated_at
                """,
                (
                    sym,
                    profile.name,
                    profile.status,
                    profile.sector,
                    (profile.category or "").strip(),
                    1 if profile.news_enabled else 0,
                    profile.default_strategy_id,
                    profile.cost_basis,
                    profile.shares,
                    float(profile.realized_pnl or 0.0),
                    profile.target_weight_pct,
                    profile.thesis,
                    profile.kill_switch,
                    json.dumps(profile.metrics, ensure_ascii=False),
                    profile.last_price,
                    profile.prev_close,
                    profile.intraday_change_pct,
                    profile.price_updated_at,
                    now,
                ),
            )
            self._upsert_fts(
                f"ticker:{sym}",
                "profile",
                sym,
                f"{sym} {profile.name} 核心逻辑",
                f"板块: {profile.sector} | 逻辑: {profile.thesis} | 证伪条件: {profile.kill_switch}",
            )
            self._conn.commit()
        updated = self.get_ticker(sym)
        assert updated is not None
        return updated

    def delete_ticker(self, symbol: str) -> bool:
        sym = symbol.upper().strip()
        with self._lock:
            for (sid,) in self._conn.execute("SELECT signal_id FROM signals WHERE symbol = ?", (sym,)).fetchall():
                self._delete_fts(f"signal:{sid}")
            self._conn.execute("DELETE FROM signals WHERE symbol = ?", (sym,))

            for (fid,) in self._conn.execute("SELECT fact_id FROM analysis_facts WHERE symbol = ?", (sym,)).fetchall():
                self._delete_fts(f"fact:{fid}")
            self._conn.execute("DELETE FROM analysis_facts WHERE symbol = ?", (sym,))

            for (nid,) in self._conn.execute("SELECT note_id FROM thought_notes WHERE symbol = ?", (sym,)).fetchall():
                self._delete_fts(f"note:{nid}")
            self._conn.execute("DELETE FROM thought_notes WHERE symbol = ?", (sym,))

            for (aid,) in self._conn.execute("SELECT action_id FROM action_journal WHERE symbol = ?", (sym,)).fetchall():
                self._delete_fts(f"action:{aid}")
            self._conn.execute("DELETE FROM action_journal WHERE symbol = ?", (sym,))

            self._conn.execute("DELETE FROM chat_messages WHERE symbol = ?", (sym,))

            for row in self._conn.execute(
                "SELECT event_id, symbols_json FROM raw_events WHERE symbols_json LIKE ?",
                (f'%"{sym}"%',),
            ).fetchall():
                try:
                    ev_syms = [str(s).upper().strip() for s in json.loads(row["symbols_json"] or "[]")]
                except json.JSONDecodeError:
                    ev_syms = []
                if ev_syms == [sym]:
                    self._delete_fts(f"event:{row['event_id']}")
                    self._conn.execute("DELETE FROM raw_events WHERE event_id = ?", (row["event_id"],))

            cur = self._conn.execute("DELETE FROM tickers WHERE symbol = ?", (sym,))
            self._delete_fts(f"ticker:{sym}")
            self._conn.commit()
            return cur.rowcount > 0

    def list_entity_links(self, symbol: str | None = None) -> list[EntityLink]:
        with self._lock:
            if symbol:
                rows = self._conn.execute(
                    "SELECT * FROM entity_links WHERE source_symbol = ? ORDER BY weight DESC",
                    (symbol.upper().strip(),),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM entity_links ORDER BY source_symbol, weight DESC"
                ).fetchall()
            return [
                EntityLink(
                    id=r["id"],
                    source_symbol=r["source_symbol"],
                    target_entity=r["target_entity"],
                    relation_type=r["relation_type"],
                    direction_note=r["direction_note"],
                    weight=r["weight"],
                )
                for r in rows
            ]

    def replace_entity_links(self, symbol: str, links: list[EntityLink]) -> None:
        sym = symbol.upper().strip()
        with self._lock:
            self._conn.execute("DELETE FROM entity_links WHERE source_symbol = ?", (sym,))
            for link in links:
                lid = link.id or f"lnk_{uuid.uuid4().hex[:10]}"
                self._conn.execute(
                    "INSERT INTO entity_links (id, source_symbol, target_entity, relation_type, direction_note, weight) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (lid, sym, link.target_entity.upper().strip(), link.relation_type, link.direction_note, link.weight),
                )
            self._conn.commit()

    # ---------------- Macro Subscriptions ----------------

    def _row_to_macro(self, row: sqlite3.Row) -> MacroSubscription:
        return MacroSubscription(
            macro_id=row["macro_id"],
            category=row["category"],
            name=row["name"],
            frequency=row["frequency"],
            enabled=bool(row["enabled"]),
            importance=row["importance"],
            next_release_at=row["next_release_at"],
            previous_value=row["previous_value"],
            consensus_value=row["consensus_value"],
            actual_value=row["actual_value"],
            unit=row["unit"],
            sensitivity_symbols=json.loads(row["sensitivity_symbols_json"] or "[]"),
            fred_series=row["fred_series"],
            notes=row["notes"],
            updated_at=row["updated_at"],
        )

    def list_macro_subscriptions(self) -> list[MacroSubscription]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM macro_subscriptions ORDER BY category, CASE importance WHEN 'critical' THEN 0 WHEN 'high' THEN 1 ELSE 2 END, name"
            ).fetchall()
            return [self._row_to_macro(r) for r in rows]

    def get_macro_subscription(self, macro_id: str) -> MacroSubscription | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM macro_subscriptions WHERE macro_id = ?", (macro_id,)
            ).fetchone()
            return self._row_to_macro(row) if row else None

    def upsert_macro_subscription(self, sub: MacroSubscription) -> MacroSubscription:
        now = utc_now_iso()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO macro_subscriptions (
                    macro_id, category, name, frequency, enabled, importance,
                    next_release_at, previous_value, consensus_value, actual_value,
                    unit, sensitivity_symbols_json, fred_series, notes, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(macro_id) DO UPDATE SET
                    category=excluded.category,
                    name=excluded.name,
                    frequency=excluded.frequency,
                    enabled=excluded.enabled,
                    importance=excluded.importance,
                    next_release_at=excluded.next_release_at,
                    previous_value=excluded.previous_value,
                    consensus_value=excluded.consensus_value,
                    actual_value=excluded.actual_value,
                    unit=excluded.unit,
                    sensitivity_symbols_json=excluded.sensitivity_symbols_json,
                    fred_series=excluded.fred_series,
                    notes=excluded.notes,
                    updated_at=excluded.updated_at
                """,
                (
                    sub.macro_id,
                    sub.category,
                    sub.name,
                    sub.frequency,
                    int(sub.enabled),
                    sub.importance,
                    sub.next_release_at,
                    sub.previous_value,
                    sub.consensus_value,
                    sub.actual_value,
                    sub.unit,
                    json.dumps(sub.sensitivity_symbols, ensure_ascii=False),
                    sub.fred_series,
                    sub.notes,
                    now,
                ),
            )
            self._conn.commit()
        saved = self.get_macro_subscription(sub.macro_id)
        assert saved is not None
        return saved

    # ---------------- Price & Valuation Triggers ----------------

    def _row_to_trigger(self, row: sqlite3.Row) -> PriceTrigger:
        return PriceTrigger(
            trigger_id=row["trigger_id"],
            symbol=row["symbol"],
            rule_type=row["rule_type"],
            threshold=row["threshold"],
            strategy_id=row["strategy_id"],
            cooldown_minutes=row["cooldown_minutes"],
            enabled=bool(row["enabled"]),
            last_triggered_at=row["last_triggered_at"],
            note=row["note"],
            created_at=row["created_at"],
        )

    def list_triggers(self, symbol: str | None = None) -> list[PriceTrigger]:
        with self._lock:
            if symbol:
                rows = self._conn.execute(
                    "SELECT * FROM price_triggers WHERE symbol = ? ORDER BY created_at DESC",
                    (symbol.upper().strip(),),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM price_triggers ORDER BY symbol, created_at DESC"
                ).fetchall()
            return [self._row_to_trigger(r) for r in rows]

    def get_trigger(self, trigger_id: str) -> PriceTrigger | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM price_triggers WHERE trigger_id = ?", (trigger_id,)
            ).fetchone()
            return self._row_to_trigger(row) if row else None

    def upsert_trigger(self, trigger: PriceTrigger) -> PriceTrigger:
        sym = trigger.symbol.upper().strip()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO price_triggers (
                    trigger_id, symbol, rule_type, threshold, strategy_id,
                    cooldown_minutes, enabled, last_triggered_at, note, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(trigger_id) DO UPDATE SET
                    rule_type=excluded.rule_type,
                    threshold=excluded.threshold,
                    strategy_id=excluded.strategy_id,
                    cooldown_minutes=excluded.cooldown_minutes,
                    enabled=excluded.enabled,
                    last_triggered_at=excluded.last_triggered_at,
                    note=excluded.note
                """,
                (
                    trigger.trigger_id,
                    sym,
                    trigger.rule_type,
                    trigger.threshold,
                    trigger.strategy_id,
                    trigger.cooldown_minutes,
                    int(trigger.enabled),
                    trigger.last_triggered_at,
                    trigger.note,
                    trigger.created_at,
                ),
            )
            self._conn.commit()
        saved = self.get_trigger(trigger.trigger_id)
        assert saved is not None
        return saved

    def delete_trigger(self, trigger_id: str) -> bool:
        with self._lock:
            cur = self._conn.execute(
                "DELETE FROM price_triggers WHERE trigger_id = ?", (trigger_id,)
            )
            self._conn.commit()
            return cur.rowcount > 0

    # ---------------- Raw Events, Signals & Facts ----------------

    def _row_to_event(self, row: sqlite3.Row) -> RawEvent:
        return RawEvent(
            event_id=row["event_id"],
            source_id=row["source_id"],
            event_type=row["event_type"],
            symbols=json.loads(row["symbols_json"] or "[]"),
            industries=json.loads(row["industries_json"] or "[]"),
            title=row["title"],
            summary=row["summary"],
            body=row["body"],
            url=row["url"],
            published_at=row["published_at"],
            raw_meta=json.loads(row["raw_meta_json"] or "{}"),
            idempotency_key=row["idempotency_key"],
            created_at=row["created_at"],
        )

    def insert_raw_event(self, event: RawEvent) -> tuple[RawEvent, bool]:
        with self._lock:
            existing = self._conn.execute(
                "SELECT * FROM raw_events WHERE idempotency_key = ?", (event.idempotency_key,)
            ).fetchone()
            if existing:
                return self._row_to_event(existing), False
            self._conn.execute(
                """
                INSERT INTO raw_events (
                    event_id, source_id, event_type, symbols_json, industries_json,
                    title, summary, body, url, published_at, raw_meta_json, idempotency_key, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event.event_id,
                    event.source_id,
                    event.event_type,
                    json.dumps(event.symbols, ensure_ascii=False),
                    json.dumps(event.industries, ensure_ascii=False),
                    event.title,
                    event.summary,
                    event.body,
                    event.url,
                    event.published_at,
                    json.dumps(event.raw_meta, ensure_ascii=False),
                    event.idempotency_key,
                    event.created_at,
                ),
            )
            primary_sym = event.symbols[0] if event.symbols else ""
            self._upsert_fts(
                f"event:{event.event_id}",
                "event",
                primary_sym,
                event.title,
                f"{event.summary}\n{event.body[:2000]}",
            )
            self._conn.commit()
            return event, True

    def get_raw_event(self, event_id: str) -> RawEvent | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM raw_events WHERE event_id = ?", (event_id,)
            ).fetchone()
            return self._row_to_event(row) if row else None

    def list_raw_events(self, symbol: str | None = None, limit: int = 50) -> list[RawEvent]:
        with self._lock:
            if symbol:
                sym = symbol.upper().strip()
                rows = self._conn.execute(
                    "SELECT * FROM raw_events WHERE symbols_json LIKE ? ORDER BY published_at DESC LIMIT ?",
                    (f'%"{sym}"%', limit),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM raw_events ORDER BY published_at DESC LIMIT ?", (limit,)
                ).fetchall()
            return [self._row_to_event(r) for r in rows]

    def _row_to_signal(self, row: sqlite3.Row) -> Signal:
        val_raw = row["valuation_json"]
        val_obj = ValuationResult(**json.loads(val_raw)) if val_raw else None
        keys = row.keys()
        return Signal(
            signal_id=row["signal_id"],
            event_id=row["event_id"],
            symbol=row["symbol"],
            strategy_id=row["strategy_id"],
            impact_score=row["impact_score"],
            direction=row["direction"],
            horizon=row["horizon"],
            transmission_path=row["transmission_path"],
            thesis_collision=bool(row["thesis_collision"]),
            summary=row["summary"],
            analysis_md=row["analysis_md"],
            valuation=val_obj,
            pushed=bool(row["pushed"]),
            created_at=row["created_at"],
            event_title=row["event_title"] if "event_title" in keys else None,
            event_type=row["event_type"] if "event_type" in keys else None,
            source_id=row["source_id"] if "source_id" in keys else None,
            event_url=row["event_url"] if "event_url" in keys else None,
        )

    def upsert_signal(self, signal: Signal) -> Signal:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO signals (
                    signal_id, event_id, symbol, strategy_id, impact_score,
                    direction, horizon, transmission_path, thesis_collision,
                    summary, analysis_md, valuation_json, pushed, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(signal_id) DO UPDATE SET
                    strategy_id=excluded.strategy_id,
                    impact_score=excluded.impact_score,
                    direction=excluded.direction,
                    horizon=excluded.horizon,
                    transmission_path=excluded.transmission_path,
                    thesis_collision=excluded.thesis_collision,
                    summary=excluded.summary,
                    analysis_md=excluded.analysis_md,
                    valuation_json=excluded.valuation_json,
                    pushed=excluded.pushed
                """,
                (
                    signal.signal_id,
                    signal.event_id,
                    signal.symbol.upper().strip(),
                    signal.strategy_id,
                    signal.impact_score,
                    signal.direction,
                    signal.horizon,
                    signal.transmission_path,
                    int(signal.thesis_collision),
                    signal.summary,
                    signal.analysis_md,
                    signal.valuation.model_dump_json() if signal.valuation else None,
                    int(signal.pushed),
                    signal.created_at,
                ),
            )
            self._upsert_fts(
                f"signal:{signal.signal_id}",
                "signal",
                signal.symbol,
                f"[{signal.symbol}] {signal.summary[:100]}",
                f"{signal.transmission_path}\n{signal.analysis_md[:2000]}",
            )
            self._conn.commit()
        saved = self.get_signal(signal.signal_id)
        assert saved is not None
        return saved

    def get_signal(self, signal_id: str) -> Signal | None:
        with self._lock:
            row = self._conn.execute(
                """
                SELECT s.*, e.title AS event_title, e.event_type AS event_type,
                       e.source_id AS source_id, e.url AS event_url
                FROM signals s
                LEFT JOIN raw_events e ON e.event_id = s.event_id
                WHERE s.signal_id = ?
                """,
                (signal_id,),
            ).fetchone()
            return self._row_to_signal(row) if row else None

    def list_signals(
        self,
        *,
        symbol: str | None = None,
        strategy_id: str | None = None,
        min_impact: int = 1,
        limit: int = 80,
    ) -> list[Signal]:
        clauses = ["s.impact_score >= ?"]
        params: list[Any] = [min_impact]
        if symbol:
            clauses.append("s.symbol = ?")
            params.append(symbol.upper().strip())
        if strategy_id:
            clauses.append("s.strategy_id = ?")
            params.append(strategy_id)
        params.append(limit)
        where = " AND ".join(clauses)
        with self._lock:
            rows = self._conn.execute(
                f"""
                SELECT s.*, e.title AS event_title, e.event_type AS event_type,
                       e.source_id AS source_id, e.url AS event_url
                FROM signals s
                LEFT JOIN raw_events e ON e.event_id = s.event_id
                WHERE {where}
                ORDER BY s.created_at DESC, s.rowid DESC, s.impact_score DESC
                LIMIT ?
                """,
                params,
            ).fetchall()
            return [self._row_to_signal(r) for r in rows]

    def add_analysis_fact(self, fact: AnalysisFact) -> AnalysisFact:
        sym = fact.symbol.upper().strip()
        with self._lock:
            self._conn.execute(
                """
                INSERT OR REPLACE INTO analysis_facts (
                    fact_id, symbol, signal_id, event_id, fact_type,
                    label, value_text, numeric_value, direction, observed_at, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    fact.fact_id,
                    sym,
                    fact.signal_id,
                    fact.event_id,
                    fact.fact_type,
                    fact.label,
                    fact.value_text,
                    fact.numeric_value,
                    fact.direction,
                    fact.observed_at,
                    fact.created_at,
                ),
            )
            self._upsert_fts(
                f"fact:{fact.fact_id}",
                "fact",
                sym,
                f"[{sym}] 关键事实: {fact.label}",
                f"{fact.fact_type} | {fact.label}: {fact.value_text} ({fact.direction})",
            )
            self._conn.commit()
        return fact

    def list_analysis_facts(self, symbol: str | None = None, limit: int = 50) -> list[AnalysisFact]:
        with self._lock:
            if symbol:
                rows = self._conn.execute(
                    "SELECT * FROM analysis_facts WHERE symbol = ? ORDER BY observed_at DESC, created_at DESC, rowid DESC LIMIT ?",
                    (symbol.upper().strip(), limit),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM analysis_facts ORDER BY observed_at DESC, created_at DESC, rowid DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            return [
                AnalysisFact(
                    fact_id=r["fact_id"],
                    symbol=r["symbol"],
                    signal_id=r["signal_id"],
                    event_id=r["event_id"],
                    fact_type=r["fact_type"],
                    label=r["label"],
                    value_text=r["value_text"],
                    numeric_value=r["numeric_value"],
                    direction=r["direction"],
                    observed_at=r["observed_at"],
                    created_at=r["created_at"],
                )
                for r in rows
            ]

    # ---------------- Notes, Actions & Behavior Insights ----------------

    def add_thought_note(self, note: ThoughtNote) -> ThoughtNote:
        sym = note.symbol.upper().strip() if note.symbol else None
        with self._lock:
            self._conn.execute(
                "INSERT INTO thought_notes (note_id, symbol, title, content, tags_json, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    note.note_id,
                    sym,
                    note.title,
                    note.content,
                    json.dumps(note.tags, ensure_ascii=False),
                    note.created_at,
                ),
            )
            self._upsert_fts(
                f"note:{note.note_id}",
                "note",
                sym or "",
                note.title,
                f"{note.content}\n标签: {' '.join(note.tags)}",
            )
            self._conn.commit()
        return note

    def list_thought_notes(self, symbol: str | None = None, limit: int = 100) -> list[ThoughtNote]:
        with self._lock:
            if symbol:
                rows = self._conn.execute(
                    "SELECT * FROM thought_notes WHERE symbol = ? ORDER BY created_at DESC LIMIT ?",
                    (symbol.upper().strip(), limit),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM thought_notes ORDER BY created_at DESC LIMIT ?", (limit,)
                ).fetchall()
            return [
                ThoughtNote(
                    note_id=r["note_id"],
                    symbol=r["symbol"],
                    title=r["title"],
                    content=r["content"],
                    tags=json.loads(r["tags_json"] or "[]"),
                    created_at=r["created_at"],
                )
                for r in rows
            ]

    def delete_thought_note(self, note_id: str) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM thought_notes WHERE note_id = ?", (note_id,))
            self._delete_fts(f"note:{note_id}")
            self._conn.commit()
            return cur.rowcount > 0

    def add_action_entry(self, entry: ActionEntry) -> ActionEntry:
        sym = entry.symbol.upper().strip()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO action_journal (
                    action_id, symbol, action_type, price, shares, rationale,
                    checklist_json, valuation_snapshot_json, executed_at, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    entry.action_id,
                    sym,
                    entry.action_type,
                    entry.price,
                    entry.shares,
                    entry.rationale,
                    json.dumps(entry.checklist, ensure_ascii=False),
                    json.dumps(entry.valuation_snapshot, ensure_ascii=False),
                    entry.executed_at,
                    entry.created_at,
                ),
            )
            self._upsert_fts(
                f"action:{entry.action_id}",
                "action",
                sym,
                f"[{sym}] 操作记录 {entry.action_type} @ {entry.price}",
                f"{entry.action_type} {entry.shares}股 @ {entry.price} | 理由: {entry.rationale}",
            )
            self._conn.commit()
        return entry

    def list_action_entries(self, symbol: str | None = None, limit: int = 100) -> list[ActionEntry]:
        with self._lock:
            if symbol:
                rows = self._conn.execute(
                    "SELECT * FROM action_journal WHERE symbol = ? ORDER BY executed_at DESC LIMIT ?",
                    (symbol.upper().strip(), limit),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM action_journal ORDER BY executed_at DESC LIMIT ?", (limit,)
                ).fetchall()
            return [
                ActionEntry(
                    action_id=r["action_id"],
                    symbol=r["symbol"],
                    action_type=r["action_type"],
                    price=r["price"],
                    shares=r["shares"],
                    rationale=r["rationale"],
                    checklist=json.loads(r["checklist_json"] or "[]"),
                    valuation_snapshot=json.loads(r["valuation_snapshot_json"] or "{}"),
                    executed_at=r["executed_at"],
                    created_at=r["created_at"],
                )
                for r in rows
            ]

    def get_action_entry(self, action_id: str) -> ActionEntry | None:
        with self._lock:
            r = self._conn.execute(
                "SELECT * FROM action_journal WHERE action_id = ?", (action_id,)
            ).fetchone()
            if not r:
                return None
            return ActionEntry(
                action_id=r["action_id"],
                symbol=r["symbol"],
                action_type=r["action_type"],
                price=r["price"],
                shares=r["shares"],
                rationale=r["rationale"],
                checklist=json.loads(r["checklist_json"] or "[]"),
                valuation_snapshot=json.loads(r["valuation_snapshot_json"] or "{}"),
                executed_at=r["executed_at"],
                created_at=r["created_at"],
            )

    def delete_action_entry(self, action_id: str) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM action_journal WHERE action_id = ?", (action_id,))
            self._delete_fts(f"action:{action_id}")
            self._conn.commit()
            return cur.rowcount > 0

    def list_action_entries_chronological(self, symbol: str) -> list[ActionEntry]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM action_journal WHERE symbol = ? ORDER BY executed_at ASC, rowid ASC",
                (symbol.upper().strip(),),
            ).fetchall()
            return [
                ActionEntry(
                    action_id=r["action_id"],
                    symbol=r["symbol"],
                    action_type=r["action_type"],
                    price=r["price"],
                    shares=r["shares"],
                    rationale=r["rationale"],
                    checklist=json.loads(r["checklist_json"] or "[]"),
                    valuation_snapshot=json.loads(r["valuation_snapshot_json"] or "{}"),
                    executed_at=r["executed_at"],
                    created_at=r["created_at"],
                )
                for r in rows
            ]

    def add_behavior_insight(self, insight: BehaviorInsight) -> BehaviorInsight:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO behavior_insights (
                    insight_id, scope, title, pattern_type, evidence_summary, guidance, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    insight.insight_id,
                    insight.scope,
                    insight.title,
                    insight.pattern_type,
                    insight.evidence_summary,
                    insight.guidance,
                    insight.created_at,
                ),
            )
            self._conn.commit()
        return insight

    def list_behavior_insights(self, limit: int = 30) -> list[BehaviorInsight]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM behavior_insights ORDER BY created_at DESC LIMIT ?", (limit,)
            ).fetchall()
            return [
                BehaviorInsight(
                    insight_id=r["insight_id"],
                    scope=r["scope"],
                    title=r["title"],
                    pattern_type=r["pattern_type"],
                    evidence_summary=r["evidence_summary"],
                    guidance=r["guidance"],
                    created_at=r["created_at"],
                )
                for r in rows
            ]

    def clear_behavior_insights(self) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM behavior_insights")
            self._conn.commit()

    # ---------------- Chat & Trajectory ----------------

    def add_chat_message(self, msg: ChatMessage) -> ChatMessage:
        sym = msg.symbol.upper().strip()
        with self._lock:
            self._conn.execute(
                "INSERT INTO chat_messages (msg_id, symbol, role, content, strategy_id, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (msg.msg_id, sym, msg.role, msg.content, msg.strategy_id, msg.created_at),
            )
            self._conn.commit()
        return msg

    def list_chat_messages(self, symbol: str, limit: int = 50) -> list[ChatMessage]:
        sym = symbol.upper().strip()
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM (SELECT rowid AS _rid, * FROM chat_messages WHERE symbol = ? ORDER BY created_at DESC, rowid DESC LIMIT ?) "
                "ORDER BY created_at ASC, _rid ASC",
                (sym, limit),
            ).fetchall()
            return [
                ChatMessage(
                    msg_id=r["msg_id"],
                    symbol=r["symbol"],
                    role=r["role"],
                    content=r["content"],
                    strategy_id=r["strategy_id"],
                    created_at=r["created_at"],
                )
                for r in rows
            ]

    def clear_chat_messages(self, symbol: str) -> int:
        sym = symbol.upper().strip()
        with self._lock:
            cur = self._conn.execute("DELETE FROM chat_messages WHERE symbol = ?", (sym,))
            self._conn.commit()
            return int(cur.rowcount or 0)

    def append_trajectory(self, entry: TrajectoryEntry) -> TrajectoryEntry:
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO trajectory_log (run_id, stage, symbol, summary, payload_json, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    entry.run_id,
                    entry.stage,
                    entry.symbol,
                    entry.summary,
                    json.dumps(entry.payload, ensure_ascii=False),
                    entry.created_at,
                ),
            )
            self._conn.commit()
            entry.seq = int(cur.lastrowid or 0)
            return entry

    def list_trajectory(self, limit: int = 100, symbol: str | None = None) -> list[TrajectoryEntry]:
        with self._lock:
            if symbol:
                rows = self._conn.execute(
                    "SELECT * FROM trajectory_log WHERE symbol = ? ORDER BY seq DESC LIMIT ?",
                    (symbol.upper().strip(), limit),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM trajectory_log ORDER BY seq DESC LIMIT ?", (limit,)
                ).fetchall()
            return [
                TrajectoryEntry(
                    seq=r["seq"],
                    run_id=r["run_id"],
                    stage=r["stage"],
                    symbol=r["symbol"],
                    summary=r["summary"],
                    payload=json.loads(r["payload_json"] or "{}"),
                    created_at=r["created_at"],
                )
                for r in rows
            ]

    # ---------------- Durable Event Queue ----------------

    def _row_to_queue(self, row: sqlite3.Row) -> QueueItem:
        return QueueItem(
            queue_id=row["queue_id"],
            idempotency_key=row["idempotency_key"],
            job_type=row["job_type"],
            payload=json.loads(row["payload_json"] or "{}"),
            status=row["status"],
            priority=row["priority"],
            attempts=row["attempts"],
            max_attempts=row["max_attempts"],
            last_error=row["last_error"],
            available_at=row["available_at"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def enqueue_job(
        self,
        job_type: str,
        payload: dict[str, Any],
        idempotency_key: str,
        priority: int = 50,
        max_attempts: int = 3,
    ) -> tuple[QueueItem, bool]:
        now = utc_now_iso()
        with self._lock:
            existing = self._conn.execute(
                "SELECT * FROM event_queue WHERE idempotency_key = ?", (idempotency_key,)
            ).fetchone()
            if existing:
                return self._row_to_queue(existing), False
            qid = f"job_{uuid.uuid4().hex[:12]}"
            self._conn.execute(
                """
                INSERT INTO event_queue (
                    queue_id, idempotency_key, job_type, payload_json, status,
                    priority, attempts, max_attempts, last_error, available_at, created_at, updated_at
                ) VALUES (?, ?, ?, ?, 'pending', ?, 0, ?, NULL, ?, ?, ?)
                """,
                (
                    qid,
                    idempotency_key,
                    job_type,
                    json.dumps(payload, ensure_ascii=False),
                    priority,
                    max_attempts,
                    now,
                    now,
                    now,
                ),
            )
            self._conn.commit()
            row = self._conn.execute("SELECT * FROM event_queue WHERE queue_id = ?", (qid,)).fetchone()
            assert row is not None
            return self._row_to_queue(row), True

    def claim_next_job(self) -> QueueItem | None:
        now = utc_now_iso()
        with self._lock:
            row = self._conn.execute(
                """
                SELECT * FROM event_queue
                WHERE status = 'pending' AND available_at <= ?
                ORDER BY priority DESC, created_at ASC
                LIMIT 1
                """,
                (now,),
            ).fetchone()
            if not row:
                return None
            self._conn.execute(
                """
                UPDATE event_queue
                SET status = 'processing', attempts = attempts + 1, updated_at = ?
                WHERE queue_id = ?
                """,
                (now, row["queue_id"]),
            )
            self._conn.commit()
            updated = self._conn.execute(
                "SELECT * FROM event_queue WHERE queue_id = ?", (row["queue_id"],)
            ).fetchone()
            return self._row_to_queue(updated) if updated else None

    def complete_job(self, queue_id: str) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE event_queue SET status = 'done', last_error = NULL, updated_at = ? WHERE queue_id = ?",
                (utc_now_iso(), queue_id),
            )
            self._conn.commit()

    def fail_job(self, queue_id: str, error: str, retry_delay_seconds: int = 15) -> None:
        now_dt = datetime.now(timezone.utc)
        with self._lock:
            row = self._conn.execute(
                "SELECT attempts, max_attempts FROM event_queue WHERE queue_id = ?", (queue_id,)
            ).fetchone()
            if not row:
                return
            attempts = int(row["attempts"])
            max_attempts = int(row["max_attempts"])
            if attempts < max_attempts:
                delay = retry_delay_seconds * (2 ** max(0, attempts - 1))
                avail = (now_dt + timedelta(seconds=delay)).replace(microsecond=0).isoformat()
                self._conn.execute(
                    "UPDATE event_queue SET status = 'pending', last_error = ?, available_at = ?, updated_at = ? "
                    "WHERE queue_id = ?",
                    (error[:500], avail, now_dt.replace(microsecond=0).isoformat(), queue_id),
                )
            else:
                self._conn.execute(
                    "UPDATE event_queue SET status = 'failed', last_error = ?, updated_at = ? WHERE queue_id = ?",
                    (error[:500], now_dt.replace(microsecond=0).isoformat(), queue_id),
                )
            self._conn.commit()

    def requeue_stale_processing_jobs(self) -> int:
        """Recover jobs left in 'processing' after an unclean shutdown/crash."""
        now = utc_now_iso()
        with self._lock:
            cur_retry = self._conn.execute(
                """
                UPDATE event_queue
                SET status = 'pending', available_at = ?, updated_at = ?,
                    last_error = COALESCE(last_error, 'recovered from interrupted processing')
                WHERE status = 'processing' AND attempts < max_attempts
                """,
                (now, now),
            )
            cur_fail = self._conn.execute(
                """
                UPDATE event_queue
                SET status = 'failed', updated_at = ?,
                    last_error = COALESCE(last_error, 'interrupted processing after max attempts')
                WHERE status = 'processing' AND attempts >= max_attempts
                """,
                (now,),
            )
            self._conn.commit()
            return int(cur_retry.rowcount + cur_fail.rowcount)

    def list_queue_items(self, status: str | None = None, limit: int = 80) -> list[QueueItem]:
        with self._lock:
            if status:
                rows = self._conn.execute(
                    "SELECT * FROM event_queue WHERE status = ? ORDER BY created_at DESC LIMIT ?",
                    (status, limit),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM event_queue ORDER BY created_at DESC LIMIT ?", (limit,)
                ).fetchall()
            return [self._row_to_queue(r) for r in rows]

    def queue_stats(self) -> dict[str, int]:
        stats = {"pending": 0, "processing": 0, "done": 0, "failed": 0}
        with self._lock:
            rows = self._conn.execute(
                "SELECT status, COUNT(*) AS cnt FROM event_queue GROUP BY status"
            ).fetchall()
            for r in rows:
                st = str(r["status"])
                stats[st] = int(r["cnt"])
        return stats

    # ---------------- FTS5 & Optional Embeddings ----------------

    def search_fts(self, query: str, symbol: str | None = None, limit: int = 10) -> list[dict[str, Any]]:
        match_q = _safe_fts_query(query)
        if not match_q:
            return []
        with self._lock:
            try:
                if symbol:
                    sym = symbol.upper().strip()
                    rows = self._conn.execute(
                        """
                        SELECT doc_id, doc_type, symbol, title, content, bm25(search_fts) AS rank
                        FROM search_fts
                        WHERE search_fts MATCH ? AND (symbol = ? OR symbol = '')
                        ORDER BY rank ASC
                        LIMIT ?
                        """,
                        (match_q, sym, limit),
                    ).fetchall()
                else:
                    rows = self._conn.execute(
                        """
                        SELECT doc_id, doc_type, symbol, title, content, bm25(search_fts) AS rank
                        FROM search_fts
                        WHERE search_fts MATCH ?
                        ORDER BY rank ASC
                        LIMIT ?
                        """,
                        (match_q, limit),
                    ).fetchall()
            except sqlite3.OperationalError:
                return []
            return [
                {
                    "doc_id": r["doc_id"],
                    "doc_type": r["doc_type"],
                    "symbol": r["symbol"],
                    "title": r["title"],
                    "snippet": (r["content"] or "")[:280],
                    "bm25_score": float(r["rank"]) if r["rank"] is not None else 0.0,
                }
                for r in rows
            ]

    def upsert_embedding(self, doc_id: str, model: str, vector: list[float]) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO embeddings (doc_id, model, vector_json, updated_at) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(doc_id) DO UPDATE SET model=excluded.model, vector_json=excluded.vector_json, updated_at=excluded.updated_at",
                (doc_id, model, json.dumps(vector), utc_now_iso()),
            )
            self._conn.commit()

    def get_embeddings(self, doc_ids: list[str], model: str) -> dict[str, list[float]]:
        if not doc_ids:
            return {}
        placeholders = ",".join("?" for _ in doc_ids)
        with self._lock:
            rows = self._conn.execute(
                f"SELECT doc_id, vector_json FROM embeddings WHERE model = ? AND doc_id IN ({placeholders})",
                [model, *doc_ids],
            ).fetchall()
            return {r["doc_id"]: json.loads(r["vector_json"]) for r in rows}

    # ---------------- Maintenance ----------------

    def prune_old_low_impact_news(self, *, max_age_days: int = 30, max_impact: int = 5) -> dict[str, int]:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=max_age_days)).isoformat()
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT signal_id FROM signals
                WHERE created_at < ? AND impact_score <= ? AND thesis_collision = 0
                """,
                (cutoff, max_impact),
            ).fetchall()
            signal_ids = [str(r["signal_id"]) for r in rows]
            if signal_ids:
                sig_placeholders = ",".join("?" for _ in signal_ids)
                self._conn.execute(
                    f"DELETE FROM signals WHERE signal_id IN ({sig_placeholders})",
                    signal_ids,
                )
                doc_ids = [f"signal:{sid}" for sid in signal_ids]
                doc_placeholders = ",".join("?" for _ in doc_ids)
                self._conn.execute(
                    f"DELETE FROM search_fts WHERE doc_id IN ({doc_placeholders})",
                    doc_ids,
                )
                self._conn.execute(
                    f"DELETE FROM embeddings WHERE doc_id IN ({doc_placeholders})",
                    doc_ids,
                )
            ev_rows = self._conn.execute(
                """
                SELECT event_id FROM raw_events
                WHERE created_at < ?
                  AND event_id NOT IN (SELECT event_id FROM signals)
                  AND event_id NOT IN (SELECT event_id FROM analysis_facts WHERE event_id IS NOT NULL)
                """,
                (cutoff,),
            ).fetchall()
            event_ids = [str(r["event_id"]) for r in ev_rows]
            if event_ids:
                ev_placeholders = ",".join("?" for _ in event_ids)
                self._conn.execute(
                    f"DELETE FROM raw_events WHERE event_id IN ({ev_placeholders})",
                    event_ids,
                )
                ev_doc_ids = [f"event:{eid}" for eid in event_ids]
                ev_doc_placeholders = ",".join("?" for _ in ev_doc_ids)
                self._conn.execute(
                    f"DELETE FROM search_fts WHERE doc_id IN ({ev_doc_placeholders})",
                    ev_doc_ids,
                )
                self._conn.execute(
                    f"DELETE FROM embeddings WHERE doc_id IN ({ev_doc_placeholders})",
                    ev_doc_ids,
                )
            self._conn.commit()
            return {"deleted_signals": len(signal_ids), "deleted_events": len(event_ids)}

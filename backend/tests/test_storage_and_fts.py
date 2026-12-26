from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from app.harness.models import RawEvent, ThoughtNote
from app.storage.migrator import apply_migrations, discover_migrations
from app.storage.seed import seed_if_empty
from app.storage.sqlite_store import SQLiteStore


def test_sqlite_wal_and_seed_defaults(tmp_path: Path) -> None:
    store = SQLiteStore(tmp_path / "test.db")
    try:
        assert store.get_journal_mode() == "wal"
        assert seed_if_empty(store) is True
        # Second call must be idempotent
        assert seed_if_empty(store) is False

        tickers = store.list_tickers()
        syms = {t.symbol for t in tickers}
        assert syms == {"NVDA", "GOOGL", "MSFT", "INTC", "SOFI", "BULL"}
        # Clean initial state: zero fake holdings, prices, or demo events/signals/notes/actions
        assert all(t.status == "watching" for t in tickers)
        assert all(t.last_price is None and t.cost_basis is None and t.shares is None for t in tickers)
        assert all(t.metrics == {} for t in tickers)
        assert store.list_raw_events() == []
        assert store.list_signals() == []
        assert store.list_thought_notes() == []
        assert store.list_action_entries() == []
        assert store.list_behavior_insights() == []

        macros = store.list_macro_subscriptions()
        assert len(macros) == 15
        enabled_macros = [m for m in macros if m.enabled]
        assert len(enabled_macros) == 7
        fred_backed = [m for m in macros if m.fred_series]
        assert len(fred_backed) >= 10
        assert all(m.actual_value == "" and m.consensus_value == "" for m in macros)

        nvda_links = store.list_entity_links("NVDA")
        assert any(l.target_entity == "TSM" for l in nvda_links)
        assert any(l.target_entity == "MSFT" for l in nvda_links)
    finally:
        store.close()


def test_fts5_search_across_notes_facts_and_signals(tmp_path: Path) -> None:
    store = SQLiteStore(tmp_path / "fts.db")
    try:
        seed_if_empty(store)
        store.insert_raw_event(
            RawEvent(
                event_id="evt_fts_cowos",
                source_id="rss_yahoo",
                event_type="industry",
                symbols=["NVDA"],
                title="TSMC CoWoS packaging capacity expands for Blackwell",
                summary="Supply chain update on CoWoS capacity.",
                body="CoWoS capacity ramp supports AI GPU shipments.",
                idempotency_key="fts:cowos:1",
            )
        )
        store.add_thought_note(
            ThoughtNote(
                note_id="note_test_1",
                symbol="BULL",
                title="Webull 期权成交弹性观察",
                content="重点追踪零售期权合约数与闲置现金利息收入的对冲关系。",
                tags=["券商", "期权"],
            )
        )
        hits = store.search_fts("CoWoS", symbol="NVDA")
        assert len(hits) >= 1
        assert any(h["doc_type"] == "event" for h in hits)

        note_hits = store.search_fts("Webull", symbol="BULL")
        assert any(h["doc_id"] == "note:note_test_1" for h in note_hits)
    finally:
        store.close()


def test_numbered_migrations_fresh_upgrade_and_incremental_v5(tmp_path: Path) -> None:
    # 1. Fresh DB applies 0001..0004 in order and records names in schema_migrations
    fresh_db = tmp_path / "fresh.db"
    store = SQLiteStore(fresh_db)
    try:
        rows = store._conn.execute(
            "SELECT version, name FROM schema_migrations ORDER BY version ASC"
        ).fetchall()
        assert [(int(r["version"]), str(r["name"])) for r in rows] == [
            (1, "initial_schema"),
            (2, "add_ticker_realized_pnl"),
            (3, "add_ticker_category"),
            (4, "add_ticker_news_enabled"),
        ]
    finally:
        store.close()

    # 2. Legacy 2-column schema_migrations at v4 upgrades schema_migrations & applies 0005 only
    mig_dir = tmp_path / "migs"
    mig_dir.mkdir()
    (mig_dir / "0001_init.sql").write_text("CREATE TABLE items (id INTEGER PRIMARY KEY);\n", encoding="utf-8")
    (mig_dir / "0004_old.sql").write_text("ALTER TABLE items ADD COLUMN old_col TEXT DEFAULT '';\n", encoding="utf-8")
    (mig_dir / "0005_add_demo_table.sql").write_text(
        "CREATE TABLE demo_v5 (id INTEGER PRIMARY KEY, label TEXT NOT NULL);\n",
        encoding="utf-8",
    )
    (mig_dir / "0006_backfill_demo.py").write_text(
        "def upgrade(conn):\n"
        "    conn.execute(\"INSERT INTO demo_v5 (id, label) VALUES (1, 'ok')\")\n",
        encoding="utf-8",
    )

    legacy_v4_db = tmp_path / "legacy_v4.db"
    conn = sqlite3.connect(str(legacy_v4_db))
    conn.executescript(
        """
        CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL);
        INSERT INTO schema_migrations (version, applied_at) VALUES (4, '2026-01-01T00:00:00+00:00');
        """
    )
    conn.commit()
    try:
        applied = apply_migrations(conn, mig_dir)
        assert applied == [5, 6]
        row = conn.execute("SELECT label FROM demo_v5 WHERE id = 1").fetchone()
        assert row is not None and row[0] == "ok"
        recorded = conn.execute(
            "SELECT version, name FROM schema_migrations ORDER BY version ASC"
        ).fetchall()
        assert recorded == [(4, ""), (5, "add_demo_table"), (6, "backfill_demo")]
    finally:
        conn.close()


def test_migration_runner_rejects_duplicate_versions_and_rolls_back_errors(tmp_path: Path) -> None:
    dup_dir = tmp_path / "dup_migs"
    dup_dir.mkdir()
    (dup_dir / "0001_first.sql").write_text("CREATE TABLE a (id INTEGER PRIMARY KEY);\n", encoding="utf-8")
    (dup_dir / "0001_second.sql").write_text("CREATE TABLE b (id INTEGER PRIMARY KEY);\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Duplicate migration version 1"):
        discover_migrations(dup_dir)

    err_dir = tmp_path / "err_migs"
    err_dir.mkdir()
    (err_dir / "0001_ok.sql").write_text("CREATE TABLE t1 (id INTEGER PRIMARY KEY);\n", encoding="utf-8")
    (err_dir / "0002_broken.sql").write_text(
        "CREATE TABLE t2 (id INTEGER PRIMARY KEY);\n"
        "INVALID SQL STATEMENT;\n",
        encoding="utf-8",
    )

    db_path = tmp_path / "rollback.db"
    conn = sqlite3.connect(str(db_path))
    try:
        with pytest.raises(sqlite3.OperationalError):
            apply_migrations(conn, err_dir)
        tables = {
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        assert "t1" in tables
        assert "t2" not in tables
        versions = [
            r[0] for r in conn.execute("SELECT version FROM schema_migrations ORDER BY version").fetchall()
        ]
        assert versions == [1]
    finally:
        conn.close()

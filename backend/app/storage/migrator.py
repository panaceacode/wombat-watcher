from __future__ import annotations

import importlib.util
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from app.harness.models import utc_now_iso

MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"
_MIGRATION_FILE_RE = re.compile(r"^(\d+)_([a-zA-Z0-9_-]+)\.(sql|py)$")
_ADD_COLUMN_RE = re.compile(r"^\s*ALTER\s+TABLE\s+\S+\s+ADD\s+COLUMN\s+", re.IGNORECASE)


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    kind: str  # "sql" | "py"
    path: Path


def discover_migrations(migrations_dir: Path = MIGRATIONS_DIR) -> list[Migration]:
    """Discover numbered `.sql` and `.py` migrations sorted ascending by version."""
    if not migrations_dir.exists():
        return []
    found: dict[int, Migration] = {}
    for entry in sorted(migrations_dir.iterdir()):
        if not entry.is_file():
            continue
        match = _MIGRATION_FILE_RE.match(entry.name)
        if not match:
            continue
        version = int(match.group(1))
        name = match.group(2)
        kind = match.group(3)
        if version in found:
            raise ValueError(
                f"Duplicate migration version {version}: {found[version].path.name} and {entry.name}"
            )
        found[version] = Migration(version=version, name=name, kind=kind, path=entry)
    return [found[v] for v in sorted(found)]


def latest_schema_version(migrations_dir: Path = MIGRATIONS_DIR) -> int:
    migrations = discover_migrations(migrations_dir)
    return migrations[-1].version if migrations else 0


def _split_sql_statements(sql: str) -> list[str]:
    """Split SQL text into executable statements without using executescript() implicit commits."""
    statements: list[str] = []
    buffer: list[str] = []
    for line in sql.splitlines(keepends=True):
        buffer.append(line)
        candidate = "".join(buffer)
        if sqlite3.complete_statement(candidate):
            stripped = candidate.strip()
            if stripped and not all(
                not ln.strip() or ln.strip().startswith("--") for ln in stripped.splitlines()
            ):
                statements.append(stripped)
            buffer.clear()
    remainder = "".join(buffer).strip()
    if remainder and not all(
        not ln.strip() or ln.strip().startswith("--") for ln in remainder.splitlines()
    ):
        statements.append(remainder)
    return statements


def _ensure_migrations_table(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS schema_migrations (
            version INTEGER PRIMARY KEY,
            name TEXT NOT NULL DEFAULT '',
            applied_at TEXT NOT NULL
        )
        """
    )
    cols = {
        str(row[1])
        for row in conn.execute("PRAGMA table_info(schema_migrations)").fetchall()
    }
    if "name" not in cols:
        conn.execute("ALTER TABLE schema_migrations ADD COLUMN name TEXT NOT NULL DEFAULT ''")
    conn.commit()


def _run_python_migration(conn: sqlite3.Connection, path: Path) -> None:
    spec = importlib.util.spec_from_file_location(f"wombat_migration_{path.stem}", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load Python migration: {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    upgrade = getattr(module, "upgrade", None)
    if not callable(upgrade):
        raise ValueError(f"Python migration {path.name} must define upgrade(conn)")
    upgrade(conn)


def apply_migrations(
    conn: sqlite3.Connection,
    migrations_dir: Path = MIGRATIONS_DIR,
) -> list[int]:
    """Apply pending migrations atomically inside explicit transactions."""
    migrations = discover_migrations(migrations_dir)
    _ensure_migrations_table(conn)

    row = conn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()
    max_applied = int(row[0]) if row and row[0] is not None else 0
    is_legacy_untracked = max_applied == 0

    applied_now: list[int] = []
    # Use manual transaction control so DDL rolls back cleanly on SQLite errors.
    prev_isolation = conn.isolation_level
    conn.isolation_level = None
    try:
        for migration in migrations:
            if migration.version <= max_applied:
                continue
            conn.execute("BEGIN")
            try:
                if migration.kind == "sql":
                    sql_text = migration.path.read_text(encoding="utf-8")
                    for stmt in _split_sql_statements(sql_text):
                        try:
                            conn.execute(stmt)
                        except sqlite3.OperationalError as exc:
                            if (
                                is_legacy_untracked
                                and _ADD_COLUMN_RE.match(stmt)
                                and "duplicate column name" in str(exc).lower()
                            ):
                                continue
                            raise
                else:
                    _run_python_migration(conn, migration.path)

                conn.execute(
                    "INSERT INTO schema_migrations (version, name, applied_at) VALUES (?, ?, ?)",
                    (migration.version, migration.name, utc_now_iso()),
                )
                conn.execute("COMMIT")
                applied_now.append(migration.version)
            except Exception:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
    finally:
        conn.isolation_level = prev_isolation

    return applied_now

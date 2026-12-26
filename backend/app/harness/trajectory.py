from __future__ import annotations

import uuid
from typing import Any

from app.harness.models import TrajectoryEntry, utc_now_iso
from app.storage.base import Storage


class TrajectoryRecorder:
    """Append-only execution trajectory recorder for auditability and replay."""

    def __init__(self, store: Storage) -> None:
        self._store = store

    def new_run_id(self, prefix: str = "run") -> str:
        return f"{prefix}_{uuid.uuid4().hex[:10]}"

    def record(
        self,
        run_id: str,
        stage: str,
        summary: str,
        *,
        symbol: str | None = None,
        payload: dict[str, Any] | None = None,
    ) -> TrajectoryEntry:
        entry = TrajectoryEntry(
            run_id=run_id,
            stage=stage,
            symbol=symbol,
            summary=summary,
            payload=payload or {},
            created_at=utc_now_iso(),
        )
        return self._store.append_trajectory(entry)

from __future__ import annotations

import hashlib
import re
import shutil
from pathlib import Path
from typing import Any

import yaml

from app.harness.models import StrategyPack, ValuationSpec
from app.storage.base import Storage

_SAFE_ID_RE = re.compile(r"[^a-zA-Z0-9_-]+")
EXTERNAL_MOUNTS_KEY = "plugins.external_skill_dirs"
HIDDEN_BUILTINS_KEY = "plugins.hidden_builtin_strategies"


def _slugify(raw: str) -> str:
    text = (raw or "").strip()
    s = _SAFE_ID_RE.sub("-", text.lower()).strip("-_")
    if s:
        return s
    digest = hashlib.sha1((text or "custom").encode("utf-8")).hexdigest()[:8]
    return f"custom-{digest}"


def _parse_checklist_md(text: str) -> list[str]:
    items: list[str] = []
    for line in (text or "").splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        if s.startswith(("- [ ]", "- [x]", "- [X]")):
            s = s[5:].strip()
        elif s.startswith(("- ", "* ")):
            s = s[2:].strip()
        if s:
            items.append(s)
    return items


def _parse_skill_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    content = text or ""
    if content.startswith("---"):
        parts = content.split("---", 2)
        if len(parts) == 3:
            try:
                meta = yaml.safe_load(parts[1]) or {}
                if isinstance(meta, dict):
                    return meta, parts[2].strip()
            except yaml.YAMLError:
                pass
    return {}, content.strip()


class StrategyRegistry:
    """Loads built-in, user-created custom strategies, and read-only external SKILL.md mounts."""

    def __init__(
        self,
        store: Storage,
        builtin_dir: Path,
        user_dir: Path,
    ) -> None:
        self._store = store
        self._builtin_dir = Path(builtin_dir) / "strategies"
        self._user_dir = Path(user_dir) / "strategies"
        self._user_dir.mkdir(parents=True, exist_ok=True)
        self._builtin_ids: set[str] = set()
        self._packs: dict[str, StrategyPack] = {}
        self.reload()

    def get_hidden_builtins(self) -> list[str]:
        raw = self._store.get_setting(HIDDEN_BUILTINS_KEY, [])
        if not isinstance(raw, list):
            return []
        cleaned: list[str] = []
        seen: set[str] = set()
        for item in raw:
            s = str(item).strip()
            if s and s not in seen:
                seen.add(s)
                cleaned.append(s)
        return cleaned

    def _set_hidden_builtins(self, ids: list[str]) -> list[str]:
        cleaned: list[str] = []
        seen: set[str] = set()
        for item in ids:
            s = str(item).strip()
            if s and s not in seen:
                seen.add(s)
                cleaned.append(s)
        self._store.set_setting(HIDDEN_BUILTINS_KEY, cleaned)
        return cleaned

    def get_external_mounts(self) -> list[str]:
        raw = self._store.get_setting(EXTERNAL_MOUNTS_KEY, [])
        return [str(p) for p in raw if isinstance(p, str) and p.strip()]

    def set_external_mounts(self, paths: list[str]) -> list[str]:
        cleaned: list[str] = []
        seen: set[str] = set()
        for p in paths:
            norm = str(Path(p).expanduser().resolve()) if p.strip() else ""
            if norm and norm not in seen:
                seen.add(norm)
                cleaned.append(norm)
        self._store.set_setting(EXTERNAL_MOUNTS_KEY, cleaned)
        self.reload()
        return cleaned

    def add_external_mount(self, path_str: str) -> list[StrategyPack]:
        target = Path(path_str).expanduser().resolve()
        if not target.exists():
            raise FileNotFoundError(f"External skill directory does not exist: {target}")
        current = self.get_external_mounts()
        if str(target) not in current:
            current.append(str(target))
            self._store.set_setting(EXTERNAL_MOUNTS_KEY, current)
        self.reload()
        return [
            p
            for p in self._packs.values()
            if p.source == "external_skill" and Path(p.path).resolve().is_relative_to(target)
        ]

    def remove_external_mount(self, path_str: str) -> list[str]:
        target = str(Path(path_str).expanduser().resolve())
        updated = [p for p in self.get_external_mounts() if p != target]
        return self.set_external_mounts(updated)

    def _load_pack_dir(self, folder: Path, source: str, *, is_override: bool = False) -> StrategyPack | None:
        yaml_file = folder / "strategy.yaml"
        if not yaml_file.is_file():
            return None
        try:
            meta = yaml.safe_load(yaml_file.read_text(encoding="utf-8")) or {}
        except Exception:
            return None
        if not isinstance(meta, dict):
            return None

        pid = _slugify(str(meta.get("id") or folder.name))
        lens_file = folder / "lens.md"
        checklist_file = folder / "checklist.md"
        lens_md = lens_file.read_text(encoding="utf-8") if lens_file.is_file() else ""
        checklist = _parse_checklist_md(checklist_file.read_text(encoding="utf-8")) if checklist_file.is_file() else []

        val_raw = meta.get("valuation") or {}
        valuation = ValuationSpec(**val_raw) if isinstance(val_raw, dict) else ValuationSpec()
        script_path = folder / "valuation.py"

        return StrategyPack(
            id=pid,
            name=str(meta.get("name") or pid),
            version=str(meta.get("version") or "0.1.0"),
            author=str(meta.get("author") or source),
            description=str(meta.get("description") or ""),
            source="builtin" if source == "builtin" else "custom",
            path=str(folder),
            triggers=list(meta.get("triggers") or ["ticker", "industry", "filing", "macro", "price_trigger"]),
            push_min_impact=int(meta.get("push_min_impact") or 8),
            lens_md=lens_md,
            checklist=checklist,
            valuation=valuation,
            has_custom_script=script_path.is_file(),
            read_only=False,
            is_override=is_override,
        )

    def _discover_external_skills(self, root: Path, existing_ids: set[str] | None = None) -> list[StrategyPack]:
        packs: list[StrategyPack] = []
        if not root.exists():
            return packs

        seen_ids: set[str] = set(existing_ids) if existing_ids is not None else set(self._packs.keys())
        candidates: list[Path] = []
        if root.is_file() and root.name.upper() == "SKILL.MD":
            candidates.append(root)
        elif root.is_dir():
            # Direct SKILL.md or nested skills/*/SKILL.md (capped depth for speed)
            for p in sorted(root.glob("SKILL.md")):
                candidates.append(p)
            for p in sorted(root.glob("*/SKILL.md")):
                candidates.append(p)
            for p in sorted(root.glob("*/*/SKILL.md")):
                candidates.append(p)

        for skill_md in candidates[:30]:
            try:
                raw_text = skill_md.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            meta, body = _parse_skill_frontmatter(raw_text)
            parent_name = skill_md.parent.name
            base_pid = f"ext-{_slugify(str(meta.get('name') or parent_name))}"
            pid = base_pid
            if pid in seen_ids:
                pid = f"{base_pid}-{_slugify(parent_name)}"
            if pid in seen_ids:
                pid = f"{base_pid}-{_slugify(skill_md.parent.parent.name)}"
            idx = 2
            while pid in seen_ids:
                pid = f"{base_pid}-{idx}"
                idx += 1
            seen_ids.add(pid)
            packs.append(
                StrategyPack(
                    id=pid,
                    name=str(meta.get("name") or parent_name) + " (外部挂载)",
                    version="ext",
                    author="external",
                    description=str(meta.get("description") or f"Read-only mount from {skill_md}"),
                    source="external_skill",
                    path=str(skill_md.parent),
                    triggers=["ticker", "industry", "filing", "macro", "price_trigger"],
                    push_min_impact=8,
                    lens_md=body[:8000],
                    checklist=_parse_checklist_md(body)[:8],
                    valuation=ValuationSpec(),
                    has_custom_script=False,
                    read_only=True,
                )
            )
        return packs

    def reload(self) -> None:
        loaded: dict[str, StrategyPack] = {}
        builtin_ids: set[str] = set()
        builtin_scripts: dict[str, bool] = {}
        hidden_set = set(self.get_hidden_builtins())
        if self._builtin_dir.is_dir():
            for child in sorted(self._builtin_dir.iterdir()):
                if child.is_dir():
                    pack = self._load_pack_dir(child, "builtin")
                    if pack:
                        builtin_ids.add(pack.id)
                        builtin_scripts[pack.id] = pack.has_custom_script
                        if pack.id not in hidden_set:
                            loaded[pack.id] = pack

        if self._user_dir.is_dir():
            for child in sorted(self._user_dir.iterdir()):
                if child.is_dir():
                    raw_pack = self._load_pack_dir(child, "custom")
                    if not raw_pack or raw_pack.id in hidden_set:
                        continue
                    if raw_pack.id in builtin_ids:
                        pack = self._load_pack_dir(child, "builtin", is_override=True)
                        if pack:
                            if builtin_scripts.get(pack.id) and not pack.has_custom_script:
                                pack = pack.model_copy(update={"has_custom_script": True})
                            loaded[pack.id] = pack
                    else:
                        loaded[raw_pack.id] = raw_pack

        for mount in self.get_external_mounts():
            for ext_pack in self._discover_external_skills(Path(mount), existing_ids=set(loaded.keys())):
                loaded[ext_pack.id] = ext_pack
        self._builtin_ids = builtin_ids
        self._packs = loaded

    def list(self) -> list[StrategyPack]:
        return list(self._packs.values())

    def get(self, strategy_id: str | None) -> StrategyPack:
        if strategy_id and strategy_id in self._packs:
            return self._packs[strategy_id]
        if "fundamental-core" in self._packs:
            return self._packs["fundamental-core"]
        if self._packs:
            return next(iter(self._packs.values()))
        return StrategyPack(id="fundamental-core", name="基本面核心视角", source="builtin")

    def get_custom_script_path(self, strategy_id: str) -> Path | None:
        pack = self.get(strategy_id)
        if not pack.path or not pack.has_custom_script:
            return None
        candidate = Path(pack.path) / "valuation.py"
        return candidate if candidate.is_file() else None

    def _write_pack_to_disk(self, pack: StrategyPack) -> StrategyPack:
        folder = self._user_dir / pack.id
        folder.mkdir(parents=True, exist_ok=True)
        meta = {
            "id": pack.id,
            "name": pack.name,
            "version": pack.version,
            "author": pack.author,
            "description": pack.description,
            "triggers": pack.triggers,
            "push_min_impact": pack.push_min_impact,
            "valuation": pack.valuation.model_dump(),
        }
        (folder / "strategy.yaml").write_text(
            yaml.safe_dump(meta, allow_unicode=True, sort_keys=False),
            encoding="utf-8",
        )
        (folder / "lens.md").write_text(pack.lens_md or "", encoding="utf-8")
        checklist_md = "\n".join(f"- {item}" for item in pack.checklist if item.strip())
        (folder / "checklist.md").write_text(checklist_md + ("\n" if checklist_md else ""), encoding="utf-8")
        self.reload()
        return self.get(pack.id)

    def create_strategy(self, payload: dict[str, Any]) -> StrategyPack:
        raw_id = str(payload.get("id") or payload.get("name") or "custom")
        sid = _slugify(raw_id)
        if sid in self._packs and self._packs[sid].source == "builtin":
            sid = f"{sid}-custom"
        base_sid = sid
        idx = 2
        while sid in self._packs:
            sid = f"{base_sid}-{idx}"
            idx += 1
        val_raw = payload.get("valuation") or {}
        valuation = ValuationSpec(**val_raw) if isinstance(val_raw, dict) else ValuationSpec()
        pack = StrategyPack(
            id=sid,
            name=str(payload.get("name") or sid),
            version=str(payload.get("version") or "0.1.0"),
            author=str(payload.get("author") or "user"),
            description=str(payload.get("description") or ""),
            source="custom",
            triggers=list(payload.get("triggers") or ["ticker", "industry", "filing", "macro", "price_trigger"]),
            push_min_impact=max(1, min(10, int(payload.get("push_min_impact") or 8))),
            lens_md=str(payload.get("lens_md") or ""),
            checklist=list(payload.get("checklist") or []),
            valuation=valuation,
            read_only=False,
        )
        return self._write_pack_to_disk(pack)

    def update_strategy(self, strategy_id: str, payload: dict[str, Any]) -> StrategyPack:
        existing = self._packs.get(strategy_id)
        if not existing:
            raise KeyError(f"Strategy not found: {strategy_id}")
        if existing.read_only:
            raise PermissionError("Built-in or external mounted strategies are read-only; clone it first.")
        val_raw = payload.get("valuation")
        valuation = ValuationSpec(**val_raw) if isinstance(val_raw, dict) else existing.valuation
        push_min = payload.get("push_min_impact", existing.push_min_impact)
        updated = existing.model_copy(
            update={
                "name": str(payload.get("name", existing.name)),
                "description": str(payload.get("description", existing.description)),
                "version": str(payload.get("version", existing.version)),
                "triggers": list(payload["triggers"]) if "triggers" in payload else existing.triggers,
                "push_min_impact": max(1, min(10, int(push_min))),
                "lens_md": str(payload.get("lens_md", existing.lens_md)),
                "checklist": list(payload["checklist"]) if "checklist" in payload else existing.checklist,
                "valuation": valuation,
            }
        )
        return self._write_pack_to_disk(updated)

    def clone_strategy(self, source_id: str, new_id: str | None = None, new_name: str | None = None) -> StrategyPack:
        src = self._packs.get(source_id)
        if not src:
            raise KeyError(f"Strategy not found: {source_id}")
        cid = _slugify(new_id or f"{src.id}-copy")
        idx = 2
        base_cid = cid
        while cid in self._packs:
            cid = f"{base_cid}-{idx}"
            idx += 1
        cloned = src.model_copy(
            update={
                "id": cid,
                "name": new_name or f"{src.name} (自定义副本)",
                "source": "custom",
                "author": "user",
                "read_only": False,
                "has_custom_script": False,
            }
        )
        return self._write_pack_to_disk(cloned)

    def delete_strategy(self, strategy_id: str) -> bool:
        existing = self._packs.get(strategy_id)
        if not existing or existing.read_only:
            return False
        if len(self._packs) <= 1:
            raise ValueError("At least one strategy must remain enabled.")
        folder = self._user_dir / strategy_id
        if folder.is_dir():
            shutil.rmtree(folder)
        if strategy_id in self._builtin_ids:
            hidden = self.get_hidden_builtins()
            hidden.append(strategy_id)
            self._set_hidden_builtins(hidden)
        self.reload()
        return True

    def reset_builtin_strategy(self, strategy_id: str) -> StrategyPack:
        if strategy_id not in self._builtin_ids:
            raise KeyError(f"Built-in strategy not found: {strategy_id}")
        folder = self._user_dir / strategy_id
        if folder.is_dir():
            shutil.rmtree(folder)
        hidden = [h for h in self.get_hidden_builtins() if h != strategy_id]
        self._set_hidden_builtins(hidden)
        self.reload()
        return self.get(strategy_id)

    def restore_all_builtins(self) -> list[StrategyPack]:
        self._set_hidden_builtins([])
        self.reload()
        return self.list()

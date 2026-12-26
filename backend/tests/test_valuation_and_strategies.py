from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest

from fastapi.testclient import TestClient

from app.config import load_settings
from app.harness.financial_math import FormulaError, compute_position_stats, evaluate_valuation, safe_eval_decimal
from app.harness.models import ValuationSpec
from app.main import create_app
from app.plugins.strategies import StrategyRegistry
from app.storage.seed import seed_if_empty
from app.storage.sqlite_store import SQLiteStore


def test_safe_decimal_evaluator_blocks_unsafe_expressions() -> None:
    val = safe_eval_decimal("fcf_per_share * target_fcf_multiple", {"fcf_per_share": 6.9, "target_fcf_multiple": 30})
    assert val == Decimal("207.0")

    pb_roe = safe_eval_decimal("bvps * (roe / required_return)", {"bvps": 5.95, "roe": 0.08, "required_return": 0.10})
    assert pb_roe == Decimal("4.76")

    cond = safe_eval_decimal("fcf_per_share * 25 if fcf_per_share > 0 else forward_eps * 15", {"fcf_per_share": -0.35, "forward_eps": 1.15})
    assert cond == Decimal("17.25")

    with pytest.raises(FormulaError):
        safe_eval_decimal("__import__('os').system('echo hacked')", {})

    with pytest.raises(FormulaError):
        safe_eval_decimal("open('/etc/passwd')", {})

    with pytest.raises(FormulaError):
        safe_eval_decimal("2 ** 10000", {})


def test_valuation_fallback_and_position_stats() -> None:
    spec = ValuationSpec(
        method="fcf_multiple",
        label="FCF倍数",
        formula="fcf_per_share * target_fcf_multiple",
        fallback_formula="forward_eps * target_pe",
        params={"target_fcf_multiple": 28.0, "target_pe": 20.0},
        undervalued_mos_pct=20.0,
    )
    # INTC has negative FCF -> must fall back to forward_eps * target_pe
    res = evaluate_valuation(
        spec,
        {"fcf_per_share": -0.35, "forward_eps": 1.15},
        symbol="INTC",
        current_price=18.0,
    )
    assert res.error is None
    assert res.formula_used == "forward_eps * target_pe"
    assert res.fair_value == 23.0
    assert res.margin_of_safety_pct is not None and res.margin_of_safety_pct > 20.0
    assert res.zone == "undervalued"

    stats = compute_position_stats(100.0, 10.0, 125.0)
    assert stats["unrealized_pnl"] == 250.0
    assert stats["return_pct"] == 25.0


def test_strategy_crud_and_external_skill_mount(tmp_path: Path) -> None:
    settings = load_settings(db_path=tmp_path / "s.db", worker_enabled=False)
    store = SQLiteStore(settings.db_path)
    try:
        seed_if_empty(store)
        user_plugins_dir = tmp_path / "plugins"
        reg = StrategyRegistry(store, settings.builtin_plugins_dir, user_plugins_dir)
        ids = {s.id for s in reg.list()}
        assert "fundamental-core" in ids
        assert "macro-catalyst" in ids

        # Create custom strategy with custom valuation formula
        created = reg.create_strategy(
            {
                "id": "my-moat-dcf",
                "name": "我的护城河估值法",
                "description": "自定义 FCF 折价策略",
                "lens_md": "关注 ROIC 与再投资跑道。",
                "checklist": ["ROIC > 15%?", "资产负债表稳健?"],
                "valuation": {
                    "method": "custom_formula",
                    "label": "高标 FCF 32x",
                    "formula": "fcf_per_share * 32",
                    "undervalued_mos_pct": 15.0,
                },
            }
        )
        assert created.id == "my-moat-dcf"
        assert created.source == "custom"
        assert (user_plugins_dir / "strategies" / "my-moat-dcf" / "strategy.yaml").is_file()

        # Clone built-in
        cloned = reg.clone_strategy("fundamental-core", new_id="fc-copy", new_name="副本")
        assert cloned.read_only is False
        assert reg.delete_strategy("fc-copy") is True

        # Edit built-in -> saved as local override, persists across reload, can be reset
        orig_fc = reg.get("fundamental-core")
        assert orig_fc.read_only is False
        assert orig_fc.is_override is False
        edited_fc = reg.update_strategy(
            "fundamental-core",
            {"name": "My Edited Fundamental", "description": "Custom override desc"},
        )
        assert edited_fc.source == "builtin"
        assert edited_fc.is_override is True
        assert edited_fc.name == "My Edited Fundamental"
        reg.reload()
        reloaded_fc = reg.get("fundamental-core")
        assert reloaded_fc.is_override is True
        assert reloaded_fc.name == "My Edited Fundamental"
        assert (user_plugins_dir / "strategies" / "fundamental-core" / "strategy.yaml").is_file()

        reset_fc = reg.reset_builtin_strategy("fundamental-core")
        assert reset_fc.source == "builtin"
        assert reset_fc.is_override is False
        assert reset_fc.name == orig_fc.name
        assert not (user_plugins_dir / "strategies" / "fundamental-core").exists()

        # Delete (hide) built-in -> hidden across reload, restored via restore_all_builtins
        assert reg.delete_strategy("fundamental-core") is True
        assert "fundamental-core" not in {s.id for s in reg.list()}
        assert "fundamental-core" in reg.get_hidden_builtins()
        reg.reload()
        assert "fundamental-core" not in {s.id for s in reg.list()}
        restored = reg.restore_all_builtins()
        assert "fundamental-core" in {s.id for s in restored}
        assert reg.get_hidden_builtins() == []

        # External SKILL.md mount (read-only, zero file copy)
        ext_dir = tmp_path / "external_skills" / "demo-lens"
        ext_dir.mkdir(parents=True)
        (ext_dir / "SKILL.md").write_text(
            "---\nname: demo-external-lens\ndescription: External test lens\n---\n# External Method\n- Check margin of safety\n",
            encoding="utf-8",
        )
        mounted = reg.add_external_mount(str(ext_dir.parent))
        assert len(mounted) == 1
        assert mounted[0].source == "external_skill"
        assert mounted[0].read_only is True
        with pytest.raises(PermissionError):
            reg.update_strategy(mounted[0].id, {"name": "hack"})
        assert reg.delete_strategy(mounted[0].id) is False

        # Cannot delete the last remaining strategy (registry + API)
        for s in list(reg.list()):
            if s.read_only:
                continue
            if len(reg.list()) > 1:
                # leave only one non-readonly if needed
                if len([x for x in reg.list() if not x.read_only]) > 1:
                    reg.delete_strategy(s.id)
        reg.remove_external_mount(str(ext_dir.parent))
        assert len(reg.list()) == 1
        last_id = reg.list()[0].id
        with pytest.raises(ValueError, match="At least one strategy"):
            reg.delete_strategy(last_id)
    finally:
        store.close()

    # API round-trip: edit/reset/delete/restore built-in + 400 on deleting last strategy
    api_settings = load_settings(db_path=tmp_path / "strat_api.db", worker_enabled=False)
    app = create_app(api_settings)
    with TestClient(app) as client:
        lst = client.get("/api/plugins/strategies")
        assert lst.status_code == 200
        assert lst.json()["hidden_builtins"] == []
        orig_names = {s["id"]: s["name"] for s in lst.json()["strategies"]}

        upd = client.put("/api/plugins/strategies/fundamental-core", json={"name": "API Edited Builtin"})
        assert upd.status_code == 200
        assert upd.json()["is_override"] is True
        assert upd.json()["name"] == "API Edited Builtin"

        rst = client.post("/api/plugins/strategies/fundamental-core/reset")
        assert rst.status_code == 200
        assert rst.json()["is_override"] is False
        assert rst.json()["name"] == orig_names["fundamental-core"]

        d1 = client.delete("/api/plugins/strategies/macro-catalyst")
        assert d1.status_code == 200
        lst2 = client.get("/api/plugins/strategies").json()
        assert "macro-catalyst" in lst2["hidden_builtins"]

        # Deleting the last remaining strategy returns 400
        remaining_ids = [s["id"] for s in lst2["strategies"]]
        for sid in remaining_ids[:-1]:
            assert client.delete(f"/api/plugins/strategies/{sid}").status_code == 200
        last_resp = client.delete(f"/api/plugins/strategies/{remaining_ids[-1]}")
        assert last_resp.status_code == 400

        rest = client.post("/api/plugins/strategies/restore-builtins")
        assert rest.status_code == 200
        assert rest.json()["hidden_builtins"] == []
        assert "macro-catalyst" in {s["id"] for s in rest.json()["strategies"]}


def test_eps_fallback_and_manual_target_fair_value_override(tmp_path: Path) -> None:
    spec = ValuationSpec(
        method="fcf_multiple",
        label="FCF倍数",
        formula="fcf_per_share * target_fcf_multiple",
        fallback_formula="forward_eps * target_pe",
        params={"target_fcf_multiple": 28.0, "target_pe": 20.0},
        undervalued_mos_pct=20.0,
        overvalued_mos_pct=-15.0,
    )
    # Missing forward_eps -> auto-aliases positive eps on fallback
    fallback = evaluate_valuation(
        spec,
        {"fcf_per_share": -1.0, "eps": 5.0},
        symbol="TEST",
        current_price=80.0,
    )
    assert fallback.error is None
    assert fallback.formula_used == "forward_eps * target_pe"
    assert fallback.fair_value == 100.0
    assert fallback.margin_of_safety_pct == 20.0
    assert fallback.zone == "undervalued"

    # Manual target_fair_value overrides strategy formula unless ignored
    override = evaluate_valuation(
        spec,
        {"fcf_per_share": 2.0, "target_fair_value": 160.0},
        symbol="NVDA",
        current_price=120.0,
    )
    assert override.method == "manual_override"
    assert override.label == "手动目标价"
    assert override.formula_used == "manual_target_fair_value"
    assert override.fair_value == 160.0
    assert override.margin_of_safety_pct == 25.0
    assert override.zone == "undervalued"

    ignored = evaluate_valuation(
        spec,
        {"fcf_per_share": 2.0, "target_fair_value": 160.0},
        symbol="NVDA",
        current_price=120.0,
        ignore_manual_override=True,
    )
    assert ignored.method == "fcf_multiple"
    assert ignored.fair_value == 56.0

    # API round-trip: set, reject <= 0, clear with null
    settings = load_settings(db_path=tmp_path / "ov.db", worker_enabled=False)
    app = create_app(settings)
    with TestClient(app) as client:
        add = client.post(
            "/api/watchlist",
            json={"symbol": "AAPL", "name": "Apple", "last_price": 120.0, "metrics": {"fcf_per_share": 2.0}},
        )
        assert add.status_code == 200
        # Manual-only mode: no auto-computed fair_value when target_fair_value is unset
        assert add.json()["valuation"]["fair_value"] is None
        assert add.json()["valuation"]["margin_of_safety_pct"] is None

        bad = client.patch("/api/watchlist/AAPL", json={"metrics": {"target_fair_value": 0}})
        assert bad.status_code == 422

        upd = client.patch("/api/watchlist/AAPL", json={"metrics": {"target_fair_value": 150.0}})
        assert upd.status_code == 200
        val = upd.json()["valuation"]
        assert val["method"] == "manual_override"
        assert val["fair_value"] == 150.0
        assert val["margin_of_safety_pct"] == 20.0

        clr = client.patch("/api/watchlist/AAPL", json={"metrics": {"target_fair_value": None}})
        assert clr.status_code == 200
        val2 = clr.json()["valuation"]
        assert val2["fair_value"] is None
        assert val2["margin_of_safety_pct"] is None
        assert "target_fair_value" not in clr.json()["metrics"]

        # Calculator endpoint (/api/plugins/valuation/preview) still computes strategy formula on demand
        pv = client.post(
            "/api/plugins/valuation/preview",
            json={"symbol": "AAPL", "valuation": spec.model_dump()},
        )
        assert pv.status_code == 200
        assert pv.json()["fair_value"] == 56.0

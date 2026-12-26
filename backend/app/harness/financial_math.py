from __future__ import annotations

import ast
import importlib.util
import operator
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from typing import Any

from app.harness.models import ValuationResult, ValuationSpec, ValuationZone

_QUANT_2 = Decimal("0.01")


def _to_decimal(val: Any) -> Decimal:
    if isinstance(val, Decimal):
        return val
    if isinstance(val, bool):
        raise ValueError("Boolean is not allowed in financial math")
    try:
        d = Decimal(str(val))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"Invalid numeric value: {val!r}") from exc
    if not d.is_finite():
        raise ValueError(f"Non-finite numeric value: {val!r}")
    return d


def _round_dec(value: Decimal, digits: Decimal | int = 2) -> Decimal:
    nd = int(digits)
    if nd <= 0:
        return value.quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    fmt = "0." + ("0" * nd)
    return value.quantize(Decimal(fmt), rounding=ROUND_HALF_UP)


_BIN_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: lambda a, b: a / b if b != 0 else (_ for _ in ()).throw(ZeroDivisionError("Division by zero")),
}

_UNARY_OPS = {
    ast.UAdd: lambda a: +a,
    ast.USub: lambda a: -a,
}

_SAFE_FUNCS = {
    "min": lambda *args: min(args),
    "max": lambda *args: max(args),
    "abs": lambda a: abs(a),
    "round": _round_dec,
}


class FormulaError(ValueError):
    """Raised when a user-defined valuation formula is unsafe or cannot evaluate."""


def safe_eval_decimal(expression: str, variables: dict[str, Any]) -> Decimal:
    """Strictly AST-whitelisted Decimal expression evaluator. Never uses eval()/exec()."""
    expr = (expression or "").strip()
    if not expr:
        raise FormulaError("Formula cannot be empty")
    if len(expr) > 400:
        raise FormulaError("Formula exceeds maximum allowed length (400 chars)")

    try:
        tree = ast.parse(expr, mode="eval")
    except SyntaxError as exc:
        raise FormulaError(f"Invalid formula syntax: {exc.msg}") from exc

    env: dict[str, Decimal] = {}
    for k, v in variables.items():
        if v is None:
            continue
        try:
            env[k] = _to_decimal(v)
        except ValueError:
            continue

    def _visit(node: ast.AST) -> Decimal:
        if isinstance(node, ast.Expression):
            return _visit(node.body)
        if isinstance(node, ast.Constant):
            if isinstance(node.value, (int, float)):
                return _to_decimal(node.value)
            raise FormulaError(f"Unsupported constant: {node.value!r}")
        if isinstance(node, ast.Name):
            if node.id not in env:
                raise FormulaError(f"Unknown or missing variable: '{node.id}'")
            return env[node.id]
        if isinstance(node, ast.BinOp):
            op_fn = _BIN_OPS.get(type(node.op))
            if op_fn is None:
                raise FormulaError(f"Unsupported operator: {type(node.op).__name__}")
            return op_fn(_visit(node.left), _visit(node.right))
        if isinstance(node, ast.UnaryOp):
            u_fn = _UNARY_OPS.get(type(node.op))
            if u_fn is None:
                raise FormulaError(f"Unsupported unary operator: {type(node.op).__name__}")
            return u_fn(_visit(node.operand))
        if isinstance(node, ast.Call):
            if not isinstance(node.func, ast.Name) or node.func.id not in _SAFE_FUNCS:
                raise FormulaError("Only safe math functions (min, max, abs, round) are permitted")
            if node.keywords:
                raise FormulaError("Keyword arguments are not supported in formulas")
            args = [_visit(arg) for arg in node.args]
            if not args:
                raise FormulaError(f"Function '{node.func.id}' requires arguments")
            return _SAFE_FUNCS[node.func.id](*args)
        if isinstance(node, ast.IfExp):
            cond = _eval_compare(node.test)
            return _visit(node.body) if cond else _visit(node.orelse)
        raise FormulaError(f"Disallowed expression element: {type(node).__name__}")

    def _eval_compare(node: ast.AST) -> bool:
        if not isinstance(node, ast.Compare) or len(node.ops) != 1 or len(node.comparators) != 1:
            raise FormulaError("Only simple single comparisons are allowed in conditional expressions")
        left = _visit(node.left)
        right = _visit(node.comparators[0])
        op = node.ops[0]
        if isinstance(op, ast.Gt):
            return left > right
        if isinstance(op, ast.GtE):
            return left >= right
        if isinstance(op, ast.Lt):
            return left < right
        if isinstance(op, ast.LtE):
            return left <= right
        if isinstance(op, ast.Eq):
            return left == right
        if isinstance(op, ast.NotEq):
            return left != right
        raise FormulaError(f"Unsupported comparison: {type(op).__name__}")

    result = _visit(tree)
    if not result.is_finite():
        raise FormulaError("Formula produced a non-finite number")
    return result


def _classify_zone(mos_pct: Decimal, spec: ValuationSpec) -> ValuationZone:
    under = _to_decimal(spec.undervalued_mos_pct)
    over = _to_decimal(spec.overvalued_mos_pct)
    if mos_pct >= under:
        return "undervalued"
    if mos_pct <= over:
        return "overvalued"
    return "fair"


def _run_custom_valuation_script(
    script_path: Path,
    metrics: dict[str, Any],
    params: dict[str, Any],
) -> dict[str, Any]:
    spec = importlib.util.spec_from_file_location("wombat_custom_valuation", str(script_path))
    if spec is None or spec.loader is None:
        raise FormulaError(f"Unable to load custom valuation script: {script_path.name}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    fn = getattr(module, "evaluate", None)
    if not callable(fn):
        raise FormulaError("Custom valuation.py must expose callable evaluate(metrics, params)")
    out = fn(dict(metrics), dict(params))
    if not isinstance(out, dict):
        raise FormulaError("evaluate() must return a dict containing at least 'fair_value'")
    return out


def evaluate_valuation(
    spec: ValuationSpec,
    metrics: dict[str, float],
    *,
    symbol: str = "",
    strategy_id: str = "",
    current_price: float | None = None,
    custom_script_path: Path | None = None,
    ignore_manual_override: bool = False,
    manual_only: bool = False,
) -> ValuationResult:
    """Compute deterministic fair value & margin of safety using Decimal math."""
    merged_vars: dict[str, float] = {}
    merged_vars.update(spec.params or {})
    merged_vars.update(metrics or {})
    if ("forward_eps" not in merged_vars or merged_vars["forward_eps"] <= 0) and merged_vars.get("eps", 0) > 0:
        merged_vars["forward_eps"] = merged_vars["eps"]
    if current_price is not None:
        merged_vars["price"] = current_price

    price_val: Decimal | None = None
    if current_price is not None and current_price > 0:
        price_val = _to_decimal(current_price)
    elif "price" in merged_vars and merged_vars["price"] > 0:
        price_val = _to_decimal(merged_vars["price"])

    fair_dec: Decimal | None = None
    formula_used = spec.formula
    method_out = spec.method
    label_out = spec.label
    breakdown: dict[str, Any] = {k: round(float(v), 4) for k, v in merged_vars.items()}

    try:
        manual_fv = metrics.get("target_fair_value") if metrics else None
        has_manual = (
            not ignore_manual_override
            and isinstance(manual_fv, (int, float))
            and not isinstance(manual_fv, bool)
            and manual_fv > 0
        )
        if manual_only and not has_manual:
            return ValuationResult(
                symbol=symbol,
                strategy_id=strategy_id,
                method="manual_override",
                label="手动目标价",
                current_price=float(_round_dec(price_val, 2)) if price_val else None,
                fair_value=None,
                margin_of_safety_pct=None,
                upside_pct=None,
                zone="unknown",
                formula_used="",
                breakdown=breakdown,
                error=None,
            )
        if has_manual:
            fair_dec = _to_decimal(manual_fv)
            formula_used = "manual_target_fair_value"
            method_out = "manual_override"
            label_out = "手动目标价"
        elif spec.enable_custom_script and custom_script_path is not None and custom_script_path.is_file():
            raw = _run_custom_valuation_script(custom_script_path, merged_vars, spec.params)
            fair_dec = _to_decimal(raw["fair_value"])
            formula_used = f"script:{custom_script_path.name}"
            if isinstance(raw.get("breakdown"), dict):
                breakdown = raw["breakdown"]
        else:
            try:
                candidate = safe_eval_decimal(spec.formula, merged_vars)
                if candidate <= 0 and spec.fallback_formula:
                    candidate = safe_eval_decimal(spec.fallback_formula, merged_vars)
                    formula_used = spec.fallback_formula
                fair_dec = candidate
            except (FormulaError, ZeroDivisionError):
                if spec.fallback_formula:
                    fair_dec = safe_eval_decimal(spec.fallback_formula, merged_vars)
                    formula_used = spec.fallback_formula
                else:
                    raise

        if fair_dec is None or fair_dec <= 0:
            return ValuationResult(
                symbol=symbol,
                strategy_id=strategy_id,
                method=method_out,
                label=label_out,
                current_price=float(_round_dec(price_val, 2)) if price_val else None,
                fair_value=None,
                zone="unknown",
                formula_used=formula_used,
                breakdown=breakdown,
                error="Computed fair value is non-positive; check input metrics or fallback formula.",
            )

        fair_q = _round_dec(fair_dec, 2)
        mos_q: Decimal | None = None
        upside_q: Decimal | None = None
        zone: ValuationZone = "unknown"

        if price_val is not None and price_val > 0:
            mos_dec = ((fair_dec - price_val) / fair_dec) * Decimal("100")
            upside_dec = ((fair_dec - price_val) / price_val) * Decimal("100")
            mos_q = _round_dec(mos_dec, 2)
            upside_q = _round_dec(upside_dec, 2)
            zone = _classify_zone(mos_dec, spec)

        return ValuationResult(
            symbol=symbol,
            strategy_id=strategy_id,
            method=method_out,
            label=label_out,
            current_price=float(_round_dec(price_val, 2)) if price_val else None,
            fair_value=float(fair_q),
            margin_of_safety_pct=float(mos_q) if mos_q is not None else None,
            upside_pct=float(upside_q) if upside_q is not None else None,
            zone=zone,
            formula_used=formula_used,
            breakdown=breakdown,
        )
    except Exception as exc:
        return ValuationResult(
            symbol=symbol,
            strategy_id=strategy_id,
            method=spec.method,
            label=spec.label,
            current_price=float(_round_dec(price_val, 2)) if price_val else None,
            zone="unknown",
            formula_used=formula_used,
            breakdown=breakdown,
            error=str(exc),
        )


def compute_position_stats(
    cost_basis: float | None,
    shares: float | None,
    current_price: float | None,
    realized_pnl: float = 0.0,
) -> dict[str, float | None]:
    realized_dec = _to_decimal(realized_pnl or 0.0).quantize(_QUANT_2, rounding=ROUND_HALF_UP)
    has_shares = shares is not None and shares > 0
    sh = _to_decimal(shares) if has_shares else Decimal("0")

    cost_val_dec: Decimal | None = None
    if has_shares and cost_basis is not None and cost_basis > 0:
        cost_val_dec = (_to_decimal(cost_basis) * sh).quantize(_QUANT_2, rounding=ROUND_HALF_UP)

    mkt_val_dec: Decimal | None = None
    if has_shares and current_price is not None and current_price > 0:
        mkt_val_dec = (_to_decimal(current_price) * sh).quantize(_QUANT_2, rounding=ROUND_HALF_UP)

    unrealized_dec: Decimal | None = None
    ret_pct_dec: Decimal | None = None
    if mkt_val_dec is not None and cost_val_dec is not None and cost_val_dec > 0:
        unrealized_dec = (mkt_val_dec - cost_val_dec).quantize(_QUANT_2, rounding=ROUND_HALF_UP)
        ret_pct_dec = ((unrealized_dec / cost_val_dec) * Decimal("100")).quantize(_QUANT_2, rounding=ROUND_HALF_UP)

    total_pnl_dec = (
        (unrealized_dec + realized_dec).quantize(_QUANT_2, rounding=ROUND_HALF_UP)
        if unrealized_dec is not None
        else realized_dec
    )

    return {
        "market_value": float(mkt_val_dec) if mkt_val_dec is not None else None,
        "cost_value": float(cost_val_dec) if cost_val_dec is not None else None,
        "unrealized_pnl": float(unrealized_dec) if unrealized_dec is not None else None,
        "return_pct": float(ret_pct_dec) if ret_pct_dec is not None else None,
        "realized_pnl": float(realized_dec),
        "total_pnl": float(total_pnl_dec),
        "weight_pct": None,
    }

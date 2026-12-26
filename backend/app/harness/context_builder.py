from __future__ import annotations

from app.harness.financial_math import compute_position_stats, evaluate_valuation
from app.harness.models import StrategyPack, ValuationResult
from app.plugins.providers import ModelRouter
from app.plugins.strategies import StrategyRegistry
from app.storage.base import Storage
from app.storage.sqlite_store import cosine_similarity


class ContextBuilder:
    """3-layer context assembler: Ticker Profile + FTS5/Hybrid Search + Behavior Insights."""

    def __init__(
        self,
        store: Storage,
        strategies: StrategyRegistry,
        providers: ModelRouter,
    ) -> None:
        self._store = store
        self._strategies = strategies
        self._providers = providers

    def compute_valuation(self, symbol: str, strategy: StrategyPack, price_override: float | None = None) -> ValuationResult | None:
        profile = self._store.get_ticker(symbol)
        if not profile:
            return None
        script_path = self._strategies.get_custom_script_path(strategy.id)
        return evaluate_valuation(
            strategy.valuation,
            profile.metrics,
            symbol=profile.symbol,
            strategy_id=strategy.id,
            current_price=price_override if price_override is not None else profile.last_price,
            custom_script_path=script_path,
            manual_only=True,
        )

    async def build(
        self,
        symbol: str,
        query: str,
        strategy: StrategyPack,
        *,
        price_override: float | None = None,
    ) -> tuple[str, ValuationResult | None]:
        sym = symbol.upper().strip()
        profile = self._store.get_ticker(sym)
        if not profile:
            return f"未知标的 {sym}", None

        valuation = self.compute_valuation(sym, strategy, price_override=price_override)
        pos = compute_position_stats(profile.cost_basis, profile.shares, profile.last_price)
        links = self._store.list_entity_links(sym)
        recent_actions = self._store.list_action_entries(sym, limit=5)
        recent_facts = self._store.list_analysis_facts(sym, limit=8)
        insights = self._store.list_behavior_insights(limit=4)

        # Layer 1: Ticker Profile (always injected — never gambles on retrieval recall)
        parts: list[str] = [
            f"=== 活体档案: {profile.symbol} ({profile.name}) ===",
            f"状态: {profile.status} | 板块: {profile.sector} | 现价: ${profile.last_price} ({profile.intraday_change_pct}%)",
            f"持仓成本: {profile.cost_basis} | 股数: {profile.shares} | 浮盈亏: {pos['unrealized_pnl']} ({pos['return_pct']}%)",
            f"核心逻辑 (Thesis): {profile.thesis}",
            f"证伪红线 (Kill Switch): {profile.kill_switch}",
        ]
        if links:
            parts.append(
                "行业/供应链关联: "
                + "; ".join(f"{l.target_entity}({l.relation_type}: {l.direction_note})" for l in links[:6])
            )
        if valuation and valuation.fair_value is not None:
            parts.append(
                f"确定性估值 ({strategy.valuation.label}): 公允价=${valuation.fair_value} | "
                f"安全边际={valuation.margin_of_safety_pct}% | 区间={valuation.zone} | 公式={valuation.formula_used}"
            )
        if recent_facts:
            parts.append(
                "历史关键事实时间轴 (analysis_facts):\n"
                + "\n".join(
                    f"- [{f.observed_at[:10]}] {f.fact_type}/{f.label}: {f.value_text} ({f.direction})"
                    for f in recent_facts[:6]
                )
            )
        if recent_actions:
            parts.append(
                "近期手工操作记录:\n"
                + "\n".join(
                    f"- [{a.executed_at[:10]}] {a.action_type} {a.shares}@{a.price}: {a.rationale[:100]}"
                    for a in recent_actions
                )
            )

        # Layer 2: SQLite FTS5 BM25 (+ optional vector cosine rerank)
        hits = self._store.search_fts(query or f"{sym} {profile.sector}", symbol=sym, limit=10)
        if hits:
            cfg = self._providers.get_config()
            if cfg.embedding_model.provider_type == "openai_compat" and cfg.embedding_model.api_key:
                q_vec = await self._providers.embed_text(query)
                if q_vec:
                    doc_ids = [h["doc_id"] for h in hits]
                    vecs = self._store.get_embeddings(doc_ids, cfg.embedding_model.model)
                    hits.sort(
                        key=lambda h: cosine_similarity(q_vec, vecs.get(h["doc_id"], [])) if h["doc_id"] in vecs else -abs(h["bm25_score"]),
                        reverse=True,
                    )
            parts.append(
                "历史相关检索 (FTS5/Hybrid):\n"
                + "\n".join(f"- [{h['doc_type']}] {h['title']}: {h['snippet'][:180]}" for h in hits[:5])
            )

        # Layer 3: Distilled Behavior Insights
        if insights:
            parts.append(
                "个人行为镜子提醒:\n"
                + "\n".join(f"- ({i.pattern_type}) {i.title}: {i.guidance}" for i in insights[:3])
            )

        return "\n".join(parts), valuation

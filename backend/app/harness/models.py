from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, Field


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


TickerStatus = Literal["holding", "watching"]
EventType = Literal["ticker", "industry", "macro", "filing", "price_trigger"]
SignalDirection = Literal["bullish", "bearish", "neutral", "mixed"]
SignalHorizon = Literal["noise", "quarter", "structural"]
TriggerRuleType = Literal[
    "pct_change_abs",
    "price_above",
    "price_below",
    "valuation_mos_gte",
    "cost_deviation_pct",
]
JobStatus = Literal["pending", "processing", "done", "failed"]
ActionType = Literal["buy", "sell", "add", "trim", "hold_review"]
ValuationZone = Literal["undervalued", "fair", "overvalued", "unknown"]


class EntityLink(BaseModel):
    id: str = ""
    source_symbol: str
    target_entity: str
    relation_type: str  # supplier | customer | peer | macro | theme
    direction_note: str = ""
    weight: float = 0.8


class ValuationSpec(BaseModel):
    method: str = "fcf_multiple"  # fcf_multiple | pe_forward | pb_roe | custom_formula | custom_script
    label: str = "自由现金流倍数法"
    formula: str = "fcf_per_share * target_fcf_multiple"
    fallback_formula: str = "forward_eps * target_pe"
    params: dict[str, float] = Field(
        default_factory=lambda: {
            "target_fcf_multiple": 28.0,
            "target_pe": 24.0,
            "required_return": 0.10,
            "discount_rate": 0.10,
            "terminal_multiple": 20.0,
        }
    )
    undervalued_mos_pct: float = 20.0
    overvalued_mos_pct: float = -15.0
    enable_custom_script: bool = False


class ValuationResult(BaseModel):
    symbol: str = ""
    strategy_id: str = ""
    method: str = ""
    label: str = ""
    current_price: float | None = None
    fair_value: float | None = None
    margin_of_safety_pct: float | None = None
    upside_pct: float | None = None
    zone: ValuationZone = "unknown"
    formula_used: str = ""
    breakdown: dict[str, Any] = Field(default_factory=dict)
    error: str | None = None


class TickerProfile(BaseModel):
    symbol: str
    name: str
    status: TickerStatus = "watching"
    sector: str = ""
    category: str = ""
    news_enabled: bool = True
    default_strategy_id: str = "fundamental-core"
    cost_basis: float | None = None
    shares: float | None = None
    realized_pnl: float = 0.0
    target_weight_pct: float | None = None
    thesis: str = ""
    kill_switch: str = ""
    metrics: dict[str, float] = Field(default_factory=dict)
    last_price: float | None = None
    prev_close: float | None = None
    intraday_change_pct: float | None = None
    price_updated_at: str | None = None
    updated_at: str = Field(default_factory=utc_now_iso)
    # Enriched fields populated by API layer
    links: list[EntityLink] = Field(default_factory=list)
    valuation: ValuationResult | None = None
    position_stats: dict[str, float | None] = Field(default_factory=dict)


class MacroSubscription(BaseModel):
    macro_id: str
    category: str  # monetary | inflation_labor | growth_cross | filings_institutional
    name: str
    frequency: str
    enabled: bool = False
    importance: str = "high"  # critical | high | medium
    next_release_at: str | None = None
    previous_value: str = ""
    consensus_value: str = ""
    actual_value: str = ""
    unit: str = ""
    sensitivity_symbols: list[str] = Field(default_factory=list)
    fred_series: str | None = None
    notes: str = ""
    updated_at: str = Field(default_factory=utc_now_iso)


class PriceTrigger(BaseModel):
    trigger_id: str
    symbol: str
    rule_type: TriggerRuleType
    threshold: float
    strategy_id: str | None = None
    cooldown_minutes: int = 120
    enabled: bool = True
    last_triggered_at: str | None = None
    note: str = ""
    created_at: str = Field(default_factory=utc_now_iso)


class RawEvent(BaseModel):
    event_id: str
    source_id: str
    event_type: EventType
    symbols: list[str] = Field(default_factory=list)
    industries: list[str] = Field(default_factory=list)
    title: str
    summary: str = ""
    body: str = ""
    url: str = ""
    published_at: str = Field(default_factory=utc_now_iso)
    raw_meta: dict[str, Any] = Field(default_factory=dict)
    idempotency_key: str
    created_at: str = Field(default_factory=utc_now_iso)


class Signal(BaseModel):
    signal_id: str
    event_id: str
    symbol: str
    strategy_id: str
    impact_score: int = Field(ge=1, le=10)
    direction: SignalDirection = "neutral"
    horizon: SignalHorizon = "quarter"
    transmission_path: str = ""
    thesis_collision: bool = False
    summary: str
    analysis_md: str
    valuation: ValuationResult | None = None
    pushed: bool = False
    created_at: str = Field(default_factory=utc_now_iso)
    # Optional enriched fields
    event_title: str | None = None
    event_type: str | None = None
    source_id: str | None = None
    event_url: str | None = None


class AnalysisFact(BaseModel):
    fact_id: str
    symbol: str
    signal_id: str | None = None
    event_id: str | None = None
    fact_type: str = "metric"  # metric | guidance | macro_print | catalyst | thesis_delta | valuation
    label: str
    value_text: str
    numeric_value: float | None = None
    direction: SignalDirection = "neutral"
    observed_at: str = Field(default_factory=utc_now_iso)
    created_at: str = Field(default_factory=utc_now_iso)


class ThoughtNote(BaseModel):
    note_id: str
    symbol: str | None = None
    title: str
    content: str
    tags: list[str] = Field(default_factory=list)
    created_at: str = Field(default_factory=utc_now_iso)


class ActionEntry(BaseModel):
    action_id: str
    symbol: str
    action_type: ActionType
    price: float
    shares: float
    rationale: str = ""
    checklist: list[dict[str, Any]] = Field(default_factory=list)
    valuation_snapshot: dict[str, Any] = Field(default_factory=dict)
    executed_at: str = Field(default_factory=utc_now_iso)
    created_at: str = Field(default_factory=utc_now_iso)


class BehaviorInsight(BaseModel):
    insight_id: str
    scope: str = "portfolio"
    title: str
    pattern_type: str = "discipline"  # discipline | bias | drift | strength
    evidence_summary: str
    guidance: str
    created_at: str = Field(default_factory=utc_now_iso)


class QueueItem(BaseModel):
    queue_id: str
    idempotency_key: str
    job_type: str  # ingest_event | deep_analyze | macro_release | price_trigger
    payload: dict[str, Any] = Field(default_factory=dict)
    status: JobStatus = "pending"
    priority: int = 50
    attempts: int = 0
    max_attempts: int = 3
    last_error: str | None = None
    available_at: str = Field(default_factory=utc_now_iso)
    created_at: str = Field(default_factory=utc_now_iso)
    updated_at: str = Field(default_factory=utc_now_iso)


class TrajectoryEntry(BaseModel):
    seq: int = 0
    run_id: str
    stage: str
    symbol: str | None = None
    summary: str
    payload: dict[str, Any] = Field(default_factory=dict)
    created_at: str = Field(default_factory=utc_now_iso)


class ChatMessage(BaseModel):
    msg_id: str
    symbol: str
    role: Literal["user", "assistant"]
    content: str
    strategy_id: str | None = None
    created_at: str = Field(default_factory=utc_now_iso)


class StrategyPack(BaseModel):
    id: str
    name: str
    version: str = "0.1.0"
    author: str = "local"
    description: str = ""
    source: Literal["builtin", "custom", "external_skill"] = "custom"
    path: str = ""
    triggers: list[str] = Field(
        default_factory=lambda: ["ticker", "industry", "filing", "macro", "price_trigger"]
    )
    push_min_impact: int = 8
    lens_md: str = ""
    checklist: list[str] = Field(default_factory=list)
    valuation: ValuationSpec = Field(default_factory=ValuationSpec)
    has_custom_script: bool = False
    read_only: bool = False
    is_override: bool = False


class AlertPayload(BaseModel):
    alert_id: str
    severity: Literal["info", "warning", "critical"] = "info"
    title: str
    body: str
    symbol: str | None = None
    impact_score: int = 5
    strategy_id: str | None = None
    signal_id: str | None = None
    url: str | None = None
    thesis_collision: bool = False
    created_at: str = Field(default_factory=utc_now_iso)


class ProviderTierConfig(BaseModel):
    provider_type: Literal["openai_compat"] = "openai_compat"
    base_url: str = "https://api.openai.com/v1"
    api_key: str = ""
    model: str = "gpt-4o-mini"


class ProviderConfig(BaseModel):
    fast_model: ProviderTierConfig = Field(default_factory=ProviderTierConfig)
    reasoning_model: ProviderTierConfig = Field(default_factory=ProviderTierConfig)
    embedding_model: ProviderTierConfig = Field(
        default_factory=lambda: ProviderTierConfig(
            provider_type="openai_compat",
            base_url="https://api.openai.com/v1",
            api_key="",
            model="text-embedding-3-small",
        )
    )
    auto_promote_impact: int = 7
    auto_l2_score: bool = False
    auto_analyze: bool = False


class NotifierConfig(BaseModel):
    notifier_id: str
    name: str
    enabled: bool = False
    min_impact: int = 8
    push_on_collision: bool = True
    push_on_macro: bool = True
    push_on_price_trigger: bool = True
    config: dict[str, Any] = Field(default_factory=dict)


class SourceConfig(BaseModel):
    source_id: str
    name: str
    source_type: str  # sec_edgar | rss | macro_calendar | quote_poller
    enabled: bool = True
    poll_interval_seconds: int = 900
    config: dict[str, Any] = Field(default_factory=dict)

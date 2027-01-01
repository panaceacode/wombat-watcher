export type TickerStatus = "holding" | "watching";
export type SignalDirection = "bullish" | "bearish" | "neutral" | "mixed";
export type ValuationZone = "undervalued" | "fair" | "overvalued" | "unknown";

export interface EntityLink {
  id: string;
  source_symbol: string;
  target_entity: string;
  relation_type: string;
  direction_note: string;
  weight: number;
}

export interface ValuationSpec {
  method: string;
  label: string;
  formula: string;
  fallback_formula: string;
  params: Record<string, number>;
  undervalued_mos_pct: number;
  overvalued_mos_pct: number;
  enable_custom_script: boolean;
}

export interface ValuationResult {
  symbol: string;
  strategy_id: string;
  method: string;
  label: string;
  current_price: number | null;
  fair_value: number | null;
  margin_of_safety_pct: number | null;
  upside_pct: number | null;
  zone: ValuationZone;
  formula_used: string;
  breakdown: Record<string, number | string>;
  error: string | null;
}

export interface TickerProfile {
  symbol: string;
  name: string;
  status: TickerStatus;
  sector: string;
  category?: string;
  news_enabled?: boolean;
  default_strategy_id: string;
  cost_basis: number | null;
  shares: number | null;
  realized_pnl: number;
  target_weight_pct: number | null;
  thesis: string;
  kill_switch: string;
  metrics: Record<string, number>;
  last_price: number | null;
  prev_close: number | null;
  intraday_change_pct: number | null;
  price_updated_at: string | null;
  updated_at: string;
  links: EntityLink[];
  valuation: ValuationResult | null;
  position_stats: {
    market_value: number | null;
    cost_value: number | null;
    unrealized_pnl: number | null;
    return_pct: number | null;
    realized_pnl?: number | null;
    total_pnl?: number | null;
    weight_pct?: number | null;
  };
}

export interface PriceTrigger {
  trigger_id: string;
  symbol: string;
  rule_type:
    | "pct_change_abs"
    | "price_above"
    | "price_below"
    | "valuation_mos_gte"
    | "cost_deviation_pct";
  threshold: number;
  strategy_id: string | null;
  cooldown_minutes: number;
  enabled: boolean;
  last_triggered_at: string | null;
  note: string;
  created_at: string;
}

export interface Signal {
  signal_id: string;
  event_id: string;
  symbol: string;
  strategy_id: string;
  impact_score: number;
  direction: SignalDirection;
  horizon: "noise" | "quarter" | "structural";
  transmission_path: string;
  thesis_collision: boolean;
  summary: string;
  analysis_md: string;
  valuation: ValuationResult | null;
  pushed: boolean;
  created_at: string;
  event_title?: string | null;
  event_type?: string | null;
  source_id?: string | null;
  event_url?: string | null;
}

export interface AnalysisFact {
  fact_id: string;
  symbol: string;
  signal_id: string | null;
  event_id: string | null;
  fact_type: string;
  label: string;
  value_text: string;
  numeric_value: number | null;
  direction: SignalDirection;
  observed_at: string;
}

export interface MacroSubscription {
  macro_id: string;
  category: "monetary" | "inflation_labor" | "growth_cross" | "filings_institutional";
  name: string;
  frequency: string;
  enabled: boolean;
  importance: "critical" | "high" | "medium";
  next_release_at: string | null;
  previous_value: string;
  consensus_value: string;
  actual_value: string;
  unit: string;
  sensitivity_symbols: string[];
  fred_series?: string | null;
  notes: string;
}

export interface CalendarRelease {
  title: string;
  country: string;
  impact: string;
  release_at: string;
  forecast: string;
  previous: string;
  macro_id: string | null;
}

export interface ThoughtNote {
  note_id: string;
  symbol: string | null;
  title: string;
  content: string;
  tags: string[];
  created_at: string;
}

export interface ActionEntry {
  action_id: string;
  symbol: string;
  action_type: "buy" | "sell" | "add" | "trim" | "hold_review";
  price: number;
  shares: number;
  rationale: string;
  checklist: { item: string; checked: boolean }[];
  valuation_snapshot: Record<string, unknown>;
  executed_at: string;
}

export interface BehaviorInsight {
  insight_id: string;
  scope: string;
  title: string;
  pattern_type: "discipline" | "bias" | "drift" | "strength";
  evidence_summary: string;
  guidance: string;
  created_at: string;
}

export interface StrategyPack {
  id: string;
  name: string;
  version: string;
  author: string;
  description: string;
  source: "builtin" | "custom" | "external_skill";
  path: string;
  triggers: string[];
  push_min_impact: number;
  lens_md: string;
  checklist: string[];
  valuation: ValuationSpec;
  has_custom_script: boolean;
  read_only: boolean;
  is_override?: boolean;
}

export interface SourceConfig {
  source_id: string;
  name: string;
  source_type: string;
  enabled: boolean;
  poll_interval_seconds: number;
  config: Record<string, unknown>;
}

export interface NotifierConfig {
  notifier_id: string;
  name: string;
  enabled: boolean;
  min_impact: number;
  push_on_collision: boolean;
  push_on_macro: boolean;
  push_on_price_trigger: boolean;
  config: Record<string, string>;
}

export interface ProviderTierConfig {
  provider_type: "openai_compat";
  base_url: string;
  api_key: string;
  api_key_configured?: boolean;
  model: string;
}

export interface ProviderConfig {
  fast_model: ProviderTierConfig;
  reasoning_model: ProviderTierConfig;
  embedding_model: ProviderTierConfig;
  auto_promote_impact: number;
  auto_l2_score?: boolean;
  auto_analyze?: boolean;
}

export interface QueueItem {
  queue_id: string;
  job_type: string;
  status: "pending" | "processing" | "done" | "failed";
  priority: number;
  attempts: number;
  last_error: string | null;
  payload: Record<string, unknown>;
  updated_at: string;
}

export interface TrajectoryEntry {
  seq: number;
  run_id: string;
  stage: string;
  symbol: string | null;
  summary: string;
  created_at: string;
}

export interface ChatMessage {
  msg_id: string;
  symbol: string;
  role: "user" | "assistant";
  content: string;
  strategy_id: string | null;
  created_at: string;
}

export interface QuoteStatus {
  provider_id: string;
  provider_name: string;
  supports_streaming: boolean;
  connected: boolean;
  market_state: string;
  last_tick_at: string | null;
  error: string | null;
}

export interface QuoteProviderField {
  key: string;
  label: string;
  type: "text" | "number" | "password";
  placeholder?: string;
}

export interface QuoteProviderItem {
  provider_id: string;
  name: string;
  description: string;
  supports_streaming: boolean;
  is_custom: boolean;
  config_fields: QuoteProviderField[];
  config: Record<string, string | number | boolean>;
}

export interface QuoteProvidersResponse {
  active_provider: string;
  custom_plugins_dir: string;
  providers: QuoteProviderItem[];
  status: QuoteStatus;
}

export interface LiveQuoteEvent {
  symbol: string;
  price: number;
  prev_close: number | null;
  intraday_change_pct: number;
  market_state: string;
  source: string;
  updated_at: string;
  position_stats?: TickerProfile["position_stats"];
  valuation?: ValuationResult | null;
  metrics?: Record<string, number>;
}

export interface MCPToolInfo {
  server_id: string;
  name: string;
  full_name: string;
  description: string;
  input_schema: Record<string, unknown>;
}

export interface MCPPresetField {
  name: string;
  label: string;
  label_zh: string;
  target_kind: "env" | "header" | "url_param" | "arg" | "arg_positional";
  target_key: string;
  secret: boolean;
  required: boolean;
  placeholder: string;
  default: string;
  help_text: string;
  help_text_zh: string;
}

export interface MCPPreset {
  preset_id: string;
  display_name: string;
  display_name_zh: string;
  category: "search_web" | "docs_notes" | "browser_dev" | "communication";
  description: string;
  description_zh: string;
  transport: "stdio" | "http" | "sse";
  brand_abbr: string;
  brand_color: string;
  default_approval: "auto" | "confirm";
  requires: string;
  requires_zh: string;
  docs_url: string;
  installed: boolean;
  fields: MCPPresetField[];
}

export interface MCPServerConfig {
  server_id: string;
  name: string;
  transport: "stdio" | "http" | "sse";
  command: string;
  args: string[];
  url: string;
  env: Record<string, string>;
  headers: Record<string, string>;
  enabled: boolean;
  approval_mode: "auto" | "confirm";
  description: string;
  tool_count: number;
  tools: MCPToolInfo[];
}

export interface PendingMCPApproval {
  approval_id: string;
  symbol: string;
  tool_call_id: string;
  server_id: string;
  tool_name: string;
  arguments: Record<string, unknown>;
}

export interface MCPToolEvent {
  kind: "search" | "call";
  tool_name: string;
  server_id?: string;
  query?: string;
  count?: number;
  ok?: boolean;
  approved?: boolean;
  rejected?: boolean;
}

export interface ChatSendResponse {
  user: ChatMessage | null;
  assistant: ChatMessage | null;
  pending_approval: PendingMCPApproval | null;
  tool_events: MCPToolEvent[];
}

export interface ChatTraceStep {
  id: string;
  kind: "builtin" | "search" | "call";
  tool_name: string;
  status: "running" | "done" | "error" | "rejected";
  duration_ms?: number;
  preview?: string;
  query?: string;
  count?: number;
  server_id?: string;
}

export interface ChatMessageTrace {
  thinking: string;
  steps: ChatTraceStep[];
}

export interface ChatStreamEvent {
  event:
    | "user_saved"
    | "thinking_delta"
    | "text_delta"
    | "tool_started"
    | "tool_completed"
    | "needs_approval"
    | "done"
    | "error";
  user?: ChatMessage;
  assistant?: ChatMessage;
  delta?: string;
  id?: string;
  kind?: "builtin" | "search" | "call";
  tool_name?: string;
  server_id?: string;
  query?: string;
  count?: number;
  status?: "done" | "error" | "rejected";
  duration_ms?: number;
  preview?: string;
  pending_approval?: PendingMCPApproval;
  tool_events?: MCPToolEvent[];
  message?: string;
}

export interface LangfuseStatus {
  enabled: boolean;
  configured: boolean;
  active: boolean;
  sdk_installed: boolean;
  sdk_version: string;
  host: string;
  environment: string;
  mode: string;
  traces_emitted: number;
  last_error: string;
}

export interface LangfusePublicConfig {
  enabled: boolean;
  public_key: string;
  secret_key: string;
  secret_key_configured: boolean;
  host: string;
  environment: string;
  sample_rate: number;
  status: LangfuseStatus;
}

export interface HealthInfo {
  status: string;
  version: string;
  journal_mode: string;
  worker_running: boolean;
  queue: Record<string, number>;
  strategies_count: number;
  tickers_count: number;
  provider_mode: string;
  last_scan_at: string | null;
  last_quote_refresh_at: string | null;
  quote_status?: QuoteStatus;
  trading_enabled: boolean;
}

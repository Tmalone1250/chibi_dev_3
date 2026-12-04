export interface StopLossConfig {
  enabled: boolean;
  pnl_pct?: number | null;
  price_usd?: number | null;
}

export interface BreakEvenConfig {
  enabled: boolean;
  activation_pnl_pct: number;
  protected_net_return_pct: number;
}

export interface TrailingTakeProfitConfig {
  enabled: boolean;
  activation_pnl_pct: number;
  pullback_from_peak_price_pct: number;
}

export interface TrailingStopLossConfig {
  enabled: boolean;
  pullback_from_peak_price_pct: number;
}

export interface TakeProfitTargetConfig {
  target_id: string;
  enabled: boolean;
  trigger_mode: "PNL_PCT" | "PRICE_USD";
  trigger_value: number;
  sell_pct: number;
  quantity_basis: "REMAINING" | "ORIGINAL";
}

export interface ProtectionConfig {
  stop_loss: StopLossConfig;
  breakeven: BreakEvenConfig;
  trailing_take_profit: TrailingTakeProfitConfig;
  trailing_stop_loss: TrailingStopLossConfig;
  take_profit_targets: TakeProfitTargetConfig[];
}

export interface ProtectionPlanRecord {
  protection_id: string;
  position_id: string;
  mint: string;
  symbol: string;
  pair_address: string;
  authorized_by: string;
  config_version: number;
  status: "ACTIVE" | "PARTIALLY_FILLED" | "FILLED" | "DISABLED" | "CANCELED";
  initial_quantity_atomic: number;
  remaining_quantity_atomic: number;
  peak_price_usd?: number | null;
  peak_net_pnl_pct?: number | null;
  config: ProtectionConfig;
  state: Record<string, unknown>;
  warnings: Array<{ code: string; detail: string; at: string }>;
  last_evaluated_at?: string | null;
  last_error?: string | null;
  execution_disclaimer: string;
}

export interface ProtectionPresetRecord {
  preset_id: string;
  name: string;
  description: string;
  is_system_template: boolean;
  config: ProtectionConfig;
  authorization_disclaimer: string;
}

export interface PriceAlertRecord {
  alert_id: string;
  mint: string;
  symbol: string;
  pair_address: string;
  direction: "ABOVE" | "BELOW";
  target_price_usd: number;
  note: string;
  status: "ACTIVE" | "TRIGGERED" | "CANCELED";
  triggered_price_usd?: number | null;
  triggered_at?: string | null;
  execution_authority: "NONE";
}

export interface PaperQuoteResponse {
  mode: "PAPER";
  quote_id: string;
  side: "BUY" | "SELL";
  mint: string;
  symbol: string;
  pair_address: string;
  position_id?: string | null;
  input_amount_atomic: number;
  expected_output_atomic: number;
  token_decimals: number;
  sol_amount: number;
  token_amount_ui: number;
  price_usd?: number | null;
  estimated_fee_lamports?: number | null;
  fee_known: boolean;
  slippage_bps: number;
  price_impact_pct?: number | null;
  quote_source: string;
  status: string;
  created_at: string;
  expires_at: string;
}

export interface PaperTradeRecord {
  mode: "PAPER";
  trade_id: string;
  position_id: string;
  mint: string;
  symbol: string;
  side: "BUY" | "SELL";
  execution_authority: "MANUAL_USER" | "USER_PROTECTION";
  authorized_by: string;
  protection_rule_key?: string | null;
  sol_amount: number;
  token_amount_ui: number;
  execution_price_usd?: number | null;
  fee_lamports?: number | null;
  fee_known: boolean;
  price_impact_pct?: number | null;
  realized_pnl_sol?: number | null;
  status: "SETTLED" | "FAILED";
  created_at: string;
}

export interface PaperPositionRecord {
  mode: "PAPER";
  position_id: string;
  mint: string;
  symbol: string;
  name: string;
  pair_address: string;
  token_decimals: number;
  status: "OPEN" | "CLOSED";
  initial_token_amount: number;
  remaining_token_amount: number;
  remaining_token_ui: number;
  entry_price_usd?: number | null;
  initial_cost_sol: number;
  remaining_cost_sol: number;
  accumulated_fees_sol?: number | null;
  fee_status: "KNOWN" | "UNKNOWN";
  realized_pnl_sol: number;
  current_price_usd?: number | null;
  current_value_sol?: number | null;
  unrealized_pnl_sol?: number | null;
  unrealized_pnl_pct?: number | null;
  net_lifecycle_pnl_pct?: number | null;
  last_valuation_at?: string | null;
  opened_at: string;
  closed_at?: string | null;
  protection?: ProtectionPlanRecord | null;
}

export interface PaperAccountSummary {
  mode: "PAPER";
  account_id: string;
  initial_sol: number;
  sol_balance: number;
  realized_pnl_sol: number;
  open_positions_count: number;
  closed_positions_count: number;
  total_open_cost_sol: number;
  estimated_open_value_sol?: number | null;
  estimated_unrealized_pnl_sol?: number | null;
  valuation_complete: boolean;
}

export interface PortfolioResponse {
  mode: "PAPER";
  live_trading_enabled: false;
  account: PaperAccountSummary;
  open_positions: PaperPositionRecord[];
  closed_positions: PaperPositionRecord[];
}

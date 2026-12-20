export type NativeBalances = Record<string, string>;

type SettingAmount = { value: string };

export type ReportGrid = {
  grid_id: string;
  symbol: string;
  allocation_id: string;
  run_id: string;
  effective_profile_id: string;
  epoch_ids: string[];
  profile: {
    allocated_quote: SettingAmount;
    principal_quote: SettingAmount;
    local_max_open_buy_notional: SettingAmount;
    level_count_including_bounds: number;
    candle_interval: string;
    spacing: string;
  };
  balances: NativeBalances;
  balance_breakdown?: Record<string, { available: string; reserved: string }>;
  fees_by_asset?: NativeBalances;
  stop_state?: { status: string; scope: string | null; requested_at: string | null };
  orders?: Array<{
    managed_order_id: string; side: string; state: string; requested_base_quantity: string;
    execution_state?: string; venue_order_id?: string | null; client_order_id?: string | null;
    paired_obligation?: {
      id: string; lot_id: string; origin_order_id: string; origin_fill_id: string | null;
      age_seconds?: number | null; acquired_base?: string; intended_price?: string;
      net_base: string; paired_base: string; residual_base: string; sold_base: string;
    } | null;
  }>;
  fills?: Array<{ fill_id: string; managed_order_id: string; epoch_id: string; posting_batch_id: string | null }>;
  completed_cycles?: Array<{
    cycle_id: string;
    acquisition_quote_quantity: string;
    proceeds_quote_quantity: string;
    realized_quote_result: string;
  }>;
  current_equity_quote: string | null;
  equity_change_net_of_flows_quote?: string | null;
  unvalued_assets: string[];
};

export type TestnetCheckpoint = {
  fill_reactions?: Record<string, {
    grid_id?: string; side?: string; state: string; reason?: string | null; last_deferral?: string;
    scheduled_at?: string; at?: string; price?: string; quantity?: string; deferrals?: number;
    retry_condition?: string; claim_to_result_ms?: number;
  }>;
  account_id: string;
  account_scope_id: string;
  campaign_id: string;
  generation_id: string;
  manifest_id: string;
  source_checkpoint_id: string;
  source_revision: string;
  cutoff: string;
  source_times: { exchange_update: string; received: string };
  source_coverage_complete: boolean;
  report_readiness?: { status: string };
  placement_eligibility?: { status: string };
  grids: ReportGrid[];
  canonical_account_balances: NativeBalances;
  expected_unallocated_balances: NativeBalances;
  outside_account_balances: NativeBalances;
  unexplained_native_differences: NativeBalances;
  unsettled_native_deltas: NativeBalances;
  unresolved_execution_ids: string[];
  conflict_execution_ids: string[];
  reason_codes: string[];
  fees: { complete: boolean; by_asset: NativeBalances };
  valuation: {
    complete: boolean;
    missing_assets: string[];
    fee_conversion_complete: boolean;
    account_current_equity_quote?: string | null;
    equity_change_net_of_flows_quote?: string | null;
    market_marks: Array<{ native_asset: string; current_rate: string; observed_at: string; fresh: boolean }>;
  };
  epoch_configurations: Array<{
    epoch_id: string;
    allocation_id: string;
    configuration_id: string;
    configuration: Record<string, unknown>;
  }>;
  admission_decisions: Array<{
    decision_sequence: number;
    allocation_id: string;
    request_identity: string;
    admitted: boolean;
    reason: string | null;
    posting_batch_id: string | null;
  }>;
  posting_references: Array<{
    allocation_id: string;
    processing_position: number;
    batch_id: string;
    source_event_id: string;
  }>;
  executions: Array<{
    execution_identity: string;
    status: string;
    symbol: string;
    side: string;
    trade_id: number;
    exchange_time: string;
    base_quantity: string;
    quote_quantity: string;
    fee_asset: string | null;
    fee_quantity: string;
    fee_value_quote: string | null;
    posting_batch_id: string | null;
  }>;
};

export type TestnetReportPresentation = {
  status: string;
  sequence: number;
  checkpoint: TestnetCheckpoint | null;
  last_good_age_microseconds: number | null;
  publication_lag_microseconds: number | null;
  missing_sequence_range: [number, number] | null;
  producer_health: string | { state?: string; status?: string } | null;
  reason?: string | null;
};

export type CurrencyCode = "JPY" | "VND" | "USD" | string;
export type TxType = "expense" | "income" | "transfer" | "refund" | "adjustment";
export type SourceChannel =
  | "email"
  | "batch_screenshot"
  | "receipt_photo"
  | "voice"
  | "quick_text"
  | "csv_pdf"
  | "reconciliation";

export interface UserProfile {
  id: string;
  email: string;
  display_name: string;
  base_currency: string;
  timezone: string;
  ingest_alias_token: string;
  ingest_email: string;
  gmail_forward_status: "not_started" | "pending_verification" | "verified" | string;
  gmail_verify_url: string | null;
  gmail_verify_code?: string | null;
  settings_json: Record<string, unknown>;
}

export interface AuthTokenResponse {
  access_token: string;
  token_type: "bearer";
  expires_in: number;
  mode: "user" | "sandbox";
  user: UserProfile;
}

export interface SandboxSeedSummary {
  days_covered: number;
  accounts_count: number;
  transactions_count: number;
  pending_hitl_count: number;
  recurring_obligations_count: number;
  merged_duplicates_count: number;
  cross_currency_transfers_count: number;
}

export interface SandboxStartResponse extends AuthTokenResponse {
  seeded: SandboxSeedSummary;
}

export interface AccountItem {
  id: string;
  name: string;
  institution: string | null;
  currency: string;
  account_type: "bank" | "credit_card" | "e_wallet" | "cash" | string;
  last4_masked: string | null;
  current_balance: string;
  last_reconciled_at: string | null;
  created_at: string;
}

export interface AccountBalanceItem {
  account_id: string;
  name: string;
  institution: string | null;
  account_type: string;
  currency: string;
  balance_original: string;
  fx_rate_to_base: string;
  balance_base: string;
  fx_source: string;
  included_in_liquid: boolean;
}

export interface UpcomingObligationItem {
  obligation_id: string;
  name: string;
  cadence: string;
  next_due_date: string;
  occurrences_in_cycle: number;
  amount_original: string;
  currency: string;
  fx_rate_to_base: string;
  total_amount_base: string;
}

export interface SafeToSpendResult {
  user_id: string;
  as_of_date: string;
  base_currency: string;
  cycle_start_date: string;
  cycle_end_date: string;
  days_remaining: number;
  liquid_balance_base: string;
  credit_card_balance_base: string;
  upcoming_obligations_base: string;
  monthly_savings_target_base: string;
  safe_to_spend_total: string;
  safe_to_spend_daily: string;
  safe_to_spend_weekly: string;
  cycle_spent_base: string;
  cycle_income_base: string;
  cycle_adjustments_base: string;
  excluded_transfers_count: number;
  excluded_duplicates_count: number;
  accounts: AccountBalanceItem[];
  upcoming_obligations: UpcomingObligationItem[];
}

export interface TransactionItem {
  id: string;
  account_id: string | null;
  tx_type: TxType;
  amount_original: string;
  currency_original: string;
  fx_rate_to_base: string;
  amount_base: string;
  occurred_at: string;
  merchant_raw_sanitized: string;
  merchant_normalized: string | null;
  category_id: string | null;
  category_slug: string | null;
  transfer_group_id: string | null;
  primary_tx_id: string | null;
  source_channel: SourceChannel;
  confidence_score: number;
  status: "auto_confirmed" | "needs_review" | "merged_duplicate" | string;
  metadata_json: Record<string, unknown>;
  created_at: string;
}

export interface CategoryItem {
  id: string;
  user_id: string | null;
  slug: string;
  name_en: string;
  name_vi: string;
  name_ja: string;
  icon: string;
  kind: "expense" | "income" | "transfer" | "adjustment" | string;
}

export interface PendingHITLItem {
  id: string;
  tx_type: TxType;
  amount_original: string;
  currency_original: string;
  amount_base: string;
  occurred_at: string;
  merchant_raw_sanitized: string;
  merchant_normalized: string | null;
  category_id: string | null;
  category_slug: string | null;
  category_name_en: string | null;
  source_channel: SourceChannel;
  confidence_score: number;
  status: string;
  suggested_transfer_match_tx_id: string | null;
  suggested_duplicate_tx_id: string | null;
  metadata_json: Record<string, unknown>;
}

export interface RuleSuggestion {
  should_suggest: boolean;
  confirm_count: number;
  merchant_pattern: string;
  target_category_id: string | null;
  target_category_slug: string | null;
  target_tx_type: string | null;
  match_condition_json: Record<string, unknown>;
  reason: string;
}

export interface HITLFeedbackResult {
  transaction_id: string;
  status: string;
  tx_type: string;
  category_id: string | null;
  category_slug: string | null;
  transfer_group_id: string | null;
  memory_id: string | null;
  memory_confirm_count: number;
  rule_suggestion: RuleSuggestion | null;
  created_rule_id: string | null;
}

export interface ReconciliationResult {
  account_id: string;
  account_name: string;
  currency: string;
  previous_balance: string;
  actual_balance: string;
  drift_original: string;
  base_currency: string;
  fx_rate_to_base: string;
  drift_base: string;
  adjustment_tx_id: string | null;
  category_slug: string;
  reconciled_at: string;
  message: string;
}

export interface ExtractionTelemetry {
  extraction_tier: "template" | "llm" | "dropped_otp" | "gmail_verify";
  latency_ms: number;
  estimated_cost_usd: string;
  template_id?: string | null;
  template_status?: string | null;
  template_version?: number | null;
  template_event?: string | null;
  shadow_agreed?: boolean | null;
  llm_model?: string | null;
  trace_id?: string | null;
}

export interface IngestResult {
  job_id: string;
  channel: SourceChannel;
  action: "ingested" | "dropped_otp" | "gmail_verify" | "no_transactions";
  telemetry: ExtractionTelemetry;
  pii_redactions: number;
  pii_types: string[];
  injection_detected: boolean;
  injection_patterns: string[];
  transactions_created: number;
  transactions_skipped_duplicate: number;
  transactions: Array<{
    id: string;
    tx_type: TxType;
    amount_original: string;
    currency_original: string;
    amount_base: string | null;
    occurred_at: string;
    merchant_raw_sanitized: string;
    source_channel: SourceChannel;
    confidence_score: number;
    status: string;
    category_slug: string | null;
  }>;
}

export interface AgentCitation {
  label: string;
  value: string;
  currency: string | null;
  source: string;
}

export interface SqlValidationEntry {
  attempt: number;
  sql: string;
  success: boolean;
  row_count: number;
  tables_referenced: string[];
  violation_code: string | null;
  error: string | null;
}

export interface AgentChatResponse {
  answer: string;
  intent:
    | "safe_to_spend"
    | "standard_analytics"
    | "ad_hoc_sql"
    | "reconcile_balance"
    | "general_guidance";
  tool_badge: "typed_tool" | "sandboxed_sql" | "guidance";
  tool_name: string | null;
  base_currency: string;
  data: Record<string, unknown>;
  table_columns: string[];
  table_rows: Array<Record<string, unknown>>;
  citations: AgentCitation[];
  sql_query: string | null;
  sql_attempts: number;
  sql_validation_log: SqlValidationEntry[];
  execution_path: string[];
  trace_id: string;
  langfuse_metadata: Record<string, unknown>;
  error: string | null;
}

export type AgentStreamEvent =
  | {
      event: "node";
      node: string;
      trace_id: string;
      intent: string | null;
      selected_tool: string | null;
    }
  | {
      event: "final";
      response: AgentChatResponse;
    };

export interface DriftSimulationStep {
  step_number: number;
  stage_key: string;
  title: string;
  description: string;
  extraction_tier: string;
  template_status: string | null;
  template_version: number | null;
  template_event: string | null;
  latency_ms: number;
  estimated_cost_usd: string;
  pii_redactions: number;
  pii_types: string[];
  shadow_agreed: boolean | null;
  extracted_merchant: string | null;
  extracted_amount: string | null;
  extracted_currency: string | null;
}

export interface DriftSimulationResponse {
  simulation_id: string;
  sender_domain: string;
  total_steps: number;
  pii_redactions_total: number;
  active_zero_cost_achieved: boolean;
  drift_detected: boolean;
  recovered_to_zero_cost: boolean;
  tier1_min_latency_ms: number;
  total_estimated_cost_usd: string;
  steps: DriftSimulationStep[];
}

export interface DefenseTraceStep {
  layer: string;
  title: string;
  status: "blocked" | "neutralized" | "verified" | "passed";
  detail: string;
}

export interface InjectionSimulationResponse {
  simulation_id: string;
  attack_vector: string;
  attack_payload_redacted: string;
  sanitized_preview: string;
  pii_redactions: number;
  pii_types: string[];
  injection_detected: boolean;
  injection_risk_score: number;
  injection_patterns: string[];
  sql_guard_blocked: boolean;
  sql_guard_violation: string | null;
  extracted_tx_type: string | null;
  extracted_amount: string | null;
  extracted_currency: string | null;
  pre_attack_tx_count: number;
  post_attack_tx_count: number;
  ledger_corrupted: boolean;
  defense_steps: DefenseTraceStep[];
}

export interface SandboxTelemetryResponse {
  total_ingest_jobs: number;
  template_hits: number;
  llm_calls: number;
  dropped_otps: number;
  template_hit_rate_pct: number;
  tier1_p95_latency_ms: number;
  llm_avg_latency_ms: number;
  avg_cost_per_tx_usd: string;
  total_cost_usd: string;
  parse_error_reports_count: number;
}

export interface RedactionPreviewResponse {
  redacted_snippet: string;
  redactions_count: number;
  redaction_types: string[];
  card_last4_tokens: string[];
  safe_to_submit: boolean;
}

export interface ParseErrorReportResponse {
  report_id: string;
  accepted: boolean;
  error_category: string;
  source_channel: string;
  redacted_verified: boolean;
  aggregate_report_count: number;
  recorded_at: string;
}

export interface ProactiveAlertItem {
  id: string;
  alert_type: string;
  title: string;
  body: string;
  payload_json: Record<string, unknown>;
  dedup_key: string | null;
  is_dismissed: boolean;
  created_at: string;
}

export interface FxQuote {
  from_currency: string;
  to_currency: string;
  rate: string;
  rate_date: string;
  source: string;
}

export interface OnboardingAccountInput {
  name: string;
  institution?: string;
  currency?: string;
  account_type: "bank" | "credit_card" | "e_wallet" | "cash";
  opening_balance: string;
}

export interface OnboardingRequest {
  base_currency: "JPY" | "VND";
  timezone?: string;
  accounts?: OnboardingAccountInput[];
  monthly_fixed_bills?: string | null;
  monthly_savings_target?: string | null;
  onboarding_completed?: boolean;
}

export interface ObligationItem {
  id: string;
  name: string;
  merchant_pattern: string;
  amount: string;
  currency: string;
  cadence: string;
  next_due_date: string;
  is_confirmed: boolean;
  detected_by: string;
  created_at: string;
}

export interface OnboardingResponse {
  user: UserProfile;
  accounts: AccountItem[];
  recurring_obligation: ObligationItem | null;
  safe_to_spend: SafeToSpendResult;
}

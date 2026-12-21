export type Country = "US" | "CN";
export interface Evidence {
  label: string;
  url: string;
  field: string;
  observed_at: string | null;
}
export type PlayMode = "single" | "online" | "local";
export interface GameDetails {
  developers: string[];
  publishers: string[];
  release_date: string | null;
  play_modes: PlayMode[];
  party_sizes: Partial<Record<Exclude<PlayMode, "single">, number[]>>;
}
export interface Game {
  details?: GameDetails | null;
  id: string;
  steam_app_id: number;
  title: string;
  title_zh: string;
  aliases?: string[];
  description: string;
  themes: string[];
  genres: string[];
  platforms: string[];
  chinese_support: "verified" | "unknown" | "unsupported";
  coop: "online" | "local" | "none" | "unknown";
  horror: "yes" | "no" | "unknown";
  image_url: string;
  store_url: string;
  evidence: Evidence[];
  metadata_status: "curated" | "provider";
  estimated_hours: number | null;
}
export type PriceProvider = "cheapshark" | "steam_store";
export type Currency = "USD" | "CNY";
export interface Offer {
  id: string;
  store: string;
  price_minor: number;
  regular_price_minor: number;
  currency: Currency;
  url: string;
  country: Country;
  fetched_at: string;
  source_updated_at: string | null;
  edition: string;
  edition_scope: "listing" | "app" | "package";
  package_id: number | null;
  activation_status: "unknown" | "verified" | "unsupported";
  eligible_for_best: boolean;
  provider: PriceProvider;
}
export interface OfferResponse {
  game_id: string;
  steam_app_id: number;
  provider: PriceProvider;
  supported: boolean;
  country: Country;
  currency: Currency | null;
  offers: Offer[];
  best_offer_id: string | null;
  fetched_at: string | null;
  status: "ok" | "partial" | "unsupported" | "unavailable";
  notices: string[];
  alert_evaluation?: string;
}
export interface Recommendation {
  game: Game;
  reasons: string[];
  tradeoffs: string[];
  score: number;
  evidence_ids: string[];
}
export interface RunInput {
  query: string;
  country?: Country;
  budget_minor?: number | null;
  exclude_owned?: boolean;
  parent_run_id?: string;
  release_player_count?: boolean;
  rerank?: boolean;
  personalize?: boolean;
}
export interface RunIntent extends Record<string, unknown> {
  turn?: 1 | 2 | 3 | 4;
  reranker?: "evidence_v1" | "off";
  personalized?: boolean;
  candidate_source?: string;
  candidate_count?: number;
  lexical_candidate_count?: number;
  semantic_candidate_count?: number;
  query_embedded?: boolean;
  player_count_released?: boolean;
  rerank_pool_size?: number;
  clarification?: { question: string; options: string[] } | null;
  country?: Country;
  budget_minor?: number | null;
  exclude_owned?: boolean;
  themes?: string[];
  excluded_themes?: string[];
  platform?: string;
  players?: number | null;
  coop_required?: boolean;
  coop_mode?: "online" | "local";
  chinese_required?: boolean;
  single_player_required?: boolean;
  exclude_horror?: boolean;
}
export interface Run {
  id: string;
  status: "queued" | "running" | "completed" | "partial" | "failed" | "cancelled";
  query: string;
  intent: RunIntent;
  results: Recommendation[];
  warnings: string[];
  mode: "rules" | "llm";
  created_at: string;
  completed_at: string | null;
  attempt_count: number;
  last_checkpoint: string | null;
}
export interface User {
  id: string;
  email: string;
  email_verified: boolean;
}
export interface PriceAlertCapabilities {
  supported_price_countries: Country[];
  consent_version: string;
  consent_versions?: Partial<Record<Country, string>>;
}

export interface Capabilities {
  price_alerts: PriceAlertCapabilities;
  account_email: "disabled" | "configured";
  catalog_mode: "curated_starter" | "igdb" | "mixed";
  retrieval_mode: "keyword_baseline" | "bm25" | "hybrid" | "indexed_hybrid";
  candidate_generation?: "sql_postings_then_rerank" | "sql_semantic_rrf";
  recommendation_options?: {
    reranker: "evidence_v1";
    max_pool: number;
    max_turns: number;
    personalization_requires_login: boolean;
  };
  embedding_configured: boolean;
  catalog_import: "operator_cli";
  semantic_catalog_limit: number;
  agent_mode: "rules" | "llm";
  pricing_provider: string;
  pricing_currency: string;
  supported_price_countries: Country[];
  pricing_regions: Record<
    Country,
    { provider: PriceProvider; currency: Currency; enabled: boolean }
  >;
  limitations: string[];
}
export interface WatchItem {
  game: Game;
  target_minor: number | null;
  currency: Currency;
  country: Country;
  monitoring_status: "not_enabled";
  alert: PriceAlertState;
  created_at: string;
}
export type FeedbackKind = "like" | "dislike" | "owned" | "exclude";

export interface IndexStatus {
  status: "not_configured" | "missing" | "ready" | "stale" | "model_mismatch" | "corrupt";
  active_index_id: string | null;
  generation: number;
  document_count: number;
  dimensions: number | null;
  catalog_fingerprint: string | null;
  search_method: "exact_cosine";
  max_documents: number;
  provider_probed: false;
}

export interface PriceAlertState {
  state: "off" | "armed" | "pending" | "notified" | "failed";
  version: number;
  consent_version: string | null;
  mode: "own_query_observation";
  automatic_price_polling: false;
  external_email: false;
}
export interface NotificationItem {
  id: string;
  payload: {
    kind: "observed_target_price";
    game_id: string;
    game_title: string;
    price_minor: number;
    target_minor: number;
    currency: Currency;
    country: Country;
    provider: PriceProvider;
    steam_app_id: number | null;
    edition_scope: Offer["edition_scope"];
    package_id: number | null;
    store: string;
    offer_url: string;
    observed_at: string;
    source_updated_at: string | null;
    purchase_eligibility: "not_verified";
  };
  created_at: string;
  read_at: string | null;
}
export interface NotificationList {
  items: NotificationItem[];
  total: number;
  unread: number;
}

export interface CatalogCoverage {
  total_games: number;
  source_linked_games: number;
  description_observed: number;
  chinese_interface_verified: number;
  single_player_verified: number;
  party_size_verified: number;
  online_coop_verified: number;
  local_coop_verified: number;
  horror_unknown: number;
  with_aliases: number;
  automatic_sync: boolean;
  notes: string[];
}

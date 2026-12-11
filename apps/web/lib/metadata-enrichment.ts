export type MetadataProvider = "steam_store" | "rawg" | "igdb";

export interface MetadataProviderQuality {
  provider: MetadataProvider;
  requests: number;
  succeeded: number;
  failed: number;
  auth_requests: number;
  duration_ms_total: number;
  duration_ms_max: number;
  mean_duration_ms: number | null;
  accepted: number;
  rejected: number;
  skipped: number;
  reasons: Record<string, number>;
  fields: Record<string, number>;
}

export interface MetadataQuality {
  status: "not_observed" | "observed";
  window_days: number;
  window_start_at: number;
  observed_batches: number;
  last_observed_at: number | null;
  providers: MetadataProviderQuality[];
  notes: string[];
}

export interface EnrichmentStatus {
  status: string;
  enabled: boolean;
  configured: boolean;
  worker_recent: boolean;
  jobs_by_state: Record<string, number>;
  eligible_metadata: number;
  automatic_metadata: number;
  last_success_at: number | null;
  last_error: string | null;
  next_request_at: number;
  reserved_requests_today: number;
  request_budget: number;
  refresh_seconds: number;
  retrieval_candidate_limit: number;
  notes: string[];
  // Optional while an older API or saved fixture is still in use.
  metadata_provider?: "steam_rawg" | "steam_store" | "igdb";
  rawg_configured?: boolean;
  quality?: MetadataQuality;
}

export function metadataStatusLabel(status: string): string {
  const labels: Record<string, string> = {
    disabled: "自动资料补全未启用",
    not_configured: "缺少所选资料源的服务端配置",
    worker_not_running: "补全进程尚无近期心跳",
    backoff: "补全退避中",
    processing: "正在处理一个补全批次",
    never_enriched: "尚无成功补全批次",
    ready: "最近批次已成功，不代表全库已补齐",
  };
  return labels[status] ?? "资料补全状态未知";
}

export function metadataProviderLabel(provider: string): string {
  const labels: Record<string, string> = {
    steam_rawg: "Steam Store 主资料 + 可选 RAWG 补充",
    steam_store: "Steam Store",
    rawg: "RAWG",
    igdb: "IGDB",
  };
  return labels[provider] ?? "资料源未报告";
}

export const metadataQualityFields = [
  ["description", "简介"],
  ["platforms", "平台"],
  ["genres", "类型"],
  ["themes", "主题"],
  ["chinese_support", "中文支持"],
  ["coop", "合作模式"],
  ["horror", "恐怖内容"],
] as const;

export function metadataCoverage(count: number, accepted: number): string {
  if (accepted === 0) return "无通过观测，无法计算";
  const percentage = ((count / accepted) * 100).toLocaleString("zh-CN", {
    maximumFractionDigits: 1,
  });
  return `${count.toLocaleString("zh-CN")} / ${accepted.toLocaleString("zh-CN")}（${percentage}%）`;
}

export function metadataDuration(milliseconds: number | null): string {
  if (milliseconds === null) return "暂无观测";
  if (milliseconds < 1000)
    return `${milliseconds.toLocaleString("zh-CN", { maximumFractionDigits: 1 })} 毫秒`;
  return `${(milliseconds / 1000).toLocaleString("zh-CN", { maximumFractionDigits: 2 })} 秒`;
}

export function metadataReasonRows(reasons: Record<string, number>): [string, number][] {
  const labels: Record<string, string> = {
    unknown_error: "其他已分类错误",
    timeout: "请求超时",
    cancelled: "请求取消",
    rate_limited: "上游限流",
    authentication_failed: "认证失败",
    authentication_unavailable: "认证服务暂不可用",
    invalid_token_response: "认证返回内容不合格",
    provider_unavailable: "资料源暂不可用",
    upstream_unavailable: "上游暂不可用",
    response_too_large: "返回内容过大",
    network_unavailable: "网络不可用",
    invalid_response: "返回内容不合格",
    invalid_json: "返回格式不合格",
    not_configured: "未配置",
    unmatched: "未精确匹配",
    identity_conflict: "身份不一致",
    not_verified_base_game: "无法核验为基础游戏",
    pc_platform_missing: "缺少 PC 平台证据",
    invalid_metadata: "资料校验未通过",
    missing_description: "缺少简介",
    ambiguous_mapping: "身份映射不唯一",
    ambiguous_response_limit: "返回数量不足以排除身份歧义",
    invalid_source_timestamp: "来源时间不合格",
    invalid_game: "游戏记录不合格",
    missing_or_ambiguous_steam_mapping: "缺少唯一 Steam 身份链接",
    primary_rejected: "主资料未通过，跳过补充",
  };
  const rows = new Map<string, number>();
  for (const [key, count] of Object.entries(reasons)) {
    if (count <= 0) continue;
    const [category, code] = key.split(":", 2);
    const scope = category === "request" ? "请求" : category === "record" ? "资料" : "";
    // Do not render arbitrary upstream strings; retain totals for new fixed codes.
    const label = scope && labels[code] ? `${scope}：${labels[code]}` : "其他已分类原因";
    rows.set(label, (rows.get(label) ?? 0) + count);
  }
  return [...rows].sort(([a], [b]) => a.localeCompare(b, "zh-CN"));
}

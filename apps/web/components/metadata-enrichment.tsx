"use client";

import { useQuery } from "@tanstack/react-query";
import { api } from "@/lib/api";
import {
  metadataCoverage,
  metadataDuration,
  metadataProviderLabel,
  metadataQualityFields,
  metadataReasonRows,
  metadataStatusLabel,
} from "@/lib/metadata-enrichment";
import type { EnrichmentStatus, MetadataQuality } from "@/lib/metadata-enrichment";

function MetadataQualityPanel({ quality }: { quality: MetadataQuality | undefined }) {
  return (
    <div className="metadata-quality" data-testid="metadata-quality">
      <h3>资料来源质量观测</h3>
      {!quality ? (
        <p role="status">此服务尚未提供质量观测；不能据此判断上游是否可用。</p>
      ) : (
        <>
          <p>
            统计最近 {quality.window_days} 个 UTC 日期内已持久化的补全批次，起始日期为{" "}
            {new Date(quality.window_start_at * 1000).toLocaleDateString("zh-CN", {
              timeZone: "UTC",
            })}
            （UTC）。已记录 {quality.observed_batches.toLocaleString("zh-CN")} 个批次。
          </p>
          {quality.status === "not_observed" ? (
            <p role="status">尚无已持久化的质量观测；零计数不表示上游健康或已完成资料补全。</p>
          ) : (
            <>
              <p>
                最近观测：
                {quality.last_observed_at === null
                  ? "未提供时间"
                  : new Date(quality.last_observed_at * 1000).toLocaleString("zh-CN")}
              </p>
              <div className="metadata-quality-providers">
                {quality.providers.map((provider) => {
                  const reasons = metadataReasonRows(provider.reasons);
                  return (
                    <section
                      className="metadata-quality-provider"
                      aria-label={`${metadataProviderLabel(provider.provider)} 质量观测`}
                      key={provider.provider}
                    >
                      <h4>{metadataProviderLabel(provider.provider)}</h4>
                      <dl className="metadata-quality-counts">
                        <div>
                          <dt>已记录 HTTP 请求</dt>
                          <dd>{provider.requests.toLocaleString("zh-CN")} 次</dd>
                        </div>
                        <div>
                          <dt>请求成功 / 失败</dt>
                          <dd>
                            {provider.succeeded.toLocaleString("zh-CN")} /{" "}
                            {provider.failed.toLocaleString("zh-CN")}
                          </dd>
                        </div>
                        <div>
                          <dt>其中认证请求</dt>
                          <dd>{provider.auth_requests.toLocaleString("zh-CN")} 次</dd>
                        </div>
                      </dl>
                      <p>
                        资料校验通过 {provider.accepted.toLocaleString("zh-CN")} 次 · 拒绝{" "}
                        {provider.rejected.toLocaleString("zh-CN")} 次 · 跳过{" "}
                        {provider.skipped.toLocaleString("zh-CN")} 次
                      </p>
                      <p>
                        请求累计耗时 {metadataDuration(provider.duration_ms_total)} · 平均{" "}
                        {metadataDuration(provider.mean_duration_ms)} · 最慢单次{" "}
                        {provider.requests === 0
                          ? "暂无观测"
                          : metadataDuration(provider.duration_ms_max)}
                      </p>
                      <details className="metadata-quality-details">
                        <summary>查看字段覆盖与原因</summary>
                        <table>
                          <caption>校验通过观测中的非未知字段</caption>
                          <thead>
                            <tr>
                              <th scope="col">字段</th>
                              <th scope="col">覆盖次数 / 通过次数</th>
                            </tr>
                          </thead>
                          <tbody>
                            {metadataQualityFields.map(([field, label]) => (
                              <tr key={field}>
                                <th scope="row">{label}</th>
                                <td>
                                  {metadataCoverage(provider.fields[field] ?? 0, provider.accepted)}
                                </td>
                              </tr>
                            ))}
                          </tbody>
                        </table>
                        <h5>请求和资料处理原因</h5>
                        {reasons.length ? (
                          <ul>
                            {reasons.map(([label, count]) => (
                              <li key={label}>
                                {label}：{count.toLocaleString("zh-CN")} 次
                              </li>
                            ))}
                          </ul>
                        ) : (
                          <p>未记录分类原因；不据此判断资料完整或上游健康。</p>
                        )}
                      </details>
                    </section>
                  );
                })}
              </div>
            </>
          )}
          <p className="fine-print">
            字段覆盖的分母是资料校验通过的处理次数，同一游戏可被重复观测；这不是不同游戏数量、独立人工核验率或推荐质量分数。
            “非未知”包含明确支持或不支持，校验通过也不代表资料已经入库。 HTTP
            请求包含认证与每次重试，只统计已保存的批次；进程意外停止时尚未持久化的请求可能缺失。
          </p>
          {quality.notes.length > 0 && (
            <ul className="metadata-quality-notes">
              {quality.notes.map((note, index) => (
                <li key={index}>{note}</li>
              ))}
            </ul>
          )}
        </>
      )}
    </div>
  );
}

export function MetadataEnrichmentPanel() {
  const state = useQuery({
    queryKey: ["metadata-enrichment-status"],
    queryFn: () => api<EnrichmentStatus>("/catalog/enrichment/status"),
    staleTime: 15_000,
    refetchInterval: 30_000,
  });
  return (
    <section className="steam-directory" aria-label="自动资料补全与推荐接入">
      <div className="steam-directory-heading">
        <div>
          <strong>自动资料补全与推荐接入</strong>
          <p>按 Steam AppID 匹配资料，身份冲突不自动入库，人工资料不会被覆盖。</p>
        </div>
        <button className="text-button" disabled={state.isFetching} onClick={() => state.refetch()}>
          刷新资料状态
        </button>
      </div>
      {state.isPending ? (
        <p role="status">正在读取资料状态…</p>
      ) : state.isError ? (
        <p role="alert">资料状态读取失败；不会将失败显示为已完成，请重试。</p>
      ) : (
        <>
          <p role="status">
            <strong>{metadataStatusLabel(state.data.status)}</strong>
          </p>
          <p>
            当前资料源：{metadataProviderLabel(state.data.metadata_provider ?? "")}
            {state.data.metadata_provider === "steam_rawg" &&
              (state.data.rawg_configured === undefined
                ? "；RAWG 配置状态未报告。"
                : state.data.rawg_configured
                  ? "；RAWG 已配置，仍需以实际观测判断。"
                  : "；RAWG 补充未配置，可使用 Steam Store 主资料。")}
          </p>
          <div className="steam-directory-metrics">
            <span>有效推荐资料 {state.data.eligible_metadata.toLocaleString()} 款</span>
            <span>自动补全且有效 {state.data.automatic_metadata.toLocaleString()} 款</span>
            <span>尚未匹配 {state.data.jobs_by_state.unmatched ?? 0} 款</span>
            <span>
              待处理或退避{" "}
              {(state.data.jobs_by_state.pending ?? 0) + (state.data.jobs_by_state.backoff ?? 0)} 款
            </span>
            <span>拒绝或身份冲突 {state.data.jobs_by_state.rejected ?? 0} 款</span>
          </div>
          <p>
            最近成功批次：
            {state.data.last_success_at
              ? new Date(state.data.last_success_at * 1000).toLocaleString("zh-CN")
              : "尚无"}
          </p>
          <p>
            默认 BM25 模式下，大目录先用 SQL 词项索引召回最多 {state.data.retrieval_candidate_limit}{" "}
            款，再排序并核验条件。这种模式不是全库向量检索。
          </p>
          <p>简介保留供应商原文；字段缺失不靠模型猜测。过期或冲突的自动资料不进入推荐。</p>
          <p>
            今日请求额度预留 {state.data.reserved_requests_today.toLocaleString("zh-CN")} /{" "}
            {state.data.request_budget.toLocaleString("zh-CN")} 单位（UTC 日）。这是保守预留，
            不是实际 HTTP 请求数，也不是成功调用数。
          </p>
          {!state.data.configured && (
            <p>需部署者完成所选资料源配置并启动补全进程；不要在网页填写密钥。</p>
          )}
          {state.data.last_error && <p>最近错误：{state.data.last_error}。</p>}
          <MetadataQualityPanel quality={state.data.quality} />
        </>
      )}
    </section>
  );
}

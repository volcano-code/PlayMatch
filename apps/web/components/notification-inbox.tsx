"use client";
import { useEffect, useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api, formatMoney, readableTime } from "@/lib/api";
import { receiptUrl } from "@/lib/notification-labels";
import { editionLabel } from "@/lib/regional-offers";
import type { NotificationList } from "@/lib/types";

export function NotificationInbox({
  ownerId,
  onLogin,
}: {
  ownerId: string | null;
  onLogin: () => void;
}) {
  const [page, setPage] = useState(0);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState("");
  const client = useQueryClient();
  const alive = useRef(true);
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);
  const inbox = useQuery({
    queryKey: ["notifications", ownerId, page],
    enabled: Boolean(ownerId),
    queryFn: ({ signal }) =>
      api<NotificationList>(`/notifications?limit=20&offset=${page * 20}`, { signal }),
    retry: false,
    refetchInterval: 5000,
  });
  useEffect(() => {
    if (inbox.data && page > 0 && page * 20 >= inbox.data.total)
      setPage(Math.max(0, Math.ceil(inbox.data.total / 20) - 1));
  }, [inbox.data, page]);
  async function change(id: string, action: "read" | "delete") {
    setBusy(id);
    setError("");
    try {
      await api(`/notifications/${encodeURIComponent(id)}${action === "read" ? "/read" : ""}`, {
        method: action === "read" ? "POST" : "DELETE",
      });
    } catch (cause) {
      if (alive.current) setError(cause instanceof Error ? cause.message : "操作未确认，请刷新。");
    } finally {
      if (alive.current) {
        setBusy(null);
        await client.invalidateQueries({ queryKey: ["notifications", ownerId] });
      }
    }
  }
  return (
    <section className="saved-section" aria-labelledby="notification-heading">
      <div className="section-heading">
        <div>
          <span className="eyebrow">YOUR PRICE OBSERVATIONS</span>
          <h1 id="notification-heading">站内通知</h1>
          <p>只记录你明确开启、主动检查后命中的目标价。</p>
        </div>
        {ownerId && (
          <button
            className="button button-secondary"
            onClick={() => inbox.refetch()}
            disabled={inbox.isFetching}
          >
            刷新通知
          </button>
        )}
      </div>
      <div className="notice">
        <p>
          这里显示查价时的历史报价，购买前请核对版本、激活地区和结算价。关闭提醒会保留已有通知。
        </p>
      </div>
      {!ownerId ? (
        <div className="empty-state">
          <h3>登录后查看你的通知</h3>
          <button className="button button-primary" onClick={onLogin}>
            登录或注册
          </button>
        </div>
      ) : inbox.isPending ? (
        <p role="status">正在读取站内通知…</p>
      ) : inbox.isError ? (
        <div className="notice error" role="alert">
          <p>通知读取失败：{inbox.error.message}</p>
        </div>
      ) : (
        <>
          <p className="catalog-footnote" aria-live="polite">
            共 {inbox.data?.total || 0} 条 · 未读 {inbox.data?.unread || 0} 条
          </p>
          {inbox.data?.items.length === 0 && (
            <div className="empty-state">
              <h3>还没有站内通知</h3>
              <p>在收藏中设置目标价、开启提醒，再点击“查价并检查提醒”。</p>
            </div>
          )}
          <div className="notification-list">
            {inbox.data?.items.map((item) => {
              const receipt = item.payload;
              const url = receiptUrl(receipt);
              return (
                <article
                  className="notification-card"
                  key={item.id}
                  data-testid="notification-card"
                >
                  <div className="section-heading compact">
                    <h3>{item.payload.game_title}</h3>
                    <span className="tag">{item.read_at ? "已读" : "未读"}</span>
                  </div>
                  <div className="notification-amounts">
                    <strong className="notification-price">
                      {formatMoney(receipt.price_minor, receipt.currency)}
                    </strong>
                    <span>目标价 {formatMoney(receipt.target_minor, receipt.currency)}</span>
                  </div>
                  <p className="notification-origin">
                    {receipt.country === "CN"
                      ? "中国大陆 · Steam 商店"
                      : `美国 · ${receipt.store} · CheapShark`}
                    {receipt.steam_app_id && ` · AppID ${receipt.steam_app_id}`}
                  </p>
                  <p className="notification-detail">{editionLabel(receipt)} · 购买资格未核验</p>
                  <p className="notification-detail">
                    查价于{" "}
                    <time dateTime={receipt.observed_at}>{readableTime(receipt.observed_at)}</time>
                    {receipt.source_updated_at &&
                      ` · 来源更新于 ${readableTime(receipt.source_updated_at)}`}
                  </p>
                  <div className="watch-actions">
                    {url && (
                      <a
                        className="text-button"
                        href={url}
                        target="_blank"
                        rel="noreferrer noopener"
                      >
                        前往商店重新核验
                      </a>
                    )}
                    {!item.read_at && (
                      <button
                        className="text-button"
                        disabled={busy !== null}
                        onClick={() => change(item.id, "read")}
                      >
                        标为已读
                      </button>
                    )}
                    <button
                      className="text-button"
                      disabled={busy !== null}
                      onClick={() => change(item.id, "delete")}
                    >
                      删除通知
                    </button>
                  </div>
                </article>
              );
            })}
          </div>
          {(inbox.data?.total || 0) > 20 && (
            <div className="catalog-tabs" aria-label="通知分页">
              <button disabled={page === 0 || inbox.isFetching} onClick={() => setPage(page - 1)}>
                上一页通知
              </button>
              <span>第 {page + 1} 页</span>
              <button
                disabled={(page + 1) * 20 >= (inbox.data?.total || 0) || inbox.isFetching}
                onClick={() => setPage(page + 1)}
              >
                下一页通知
              </button>
            </div>
          )}
        </>
      )}
      {error && (
        <div className="notice error" role="alert">
          <p>{error}</p>
        </div>
      )}
    </section>
  );
}

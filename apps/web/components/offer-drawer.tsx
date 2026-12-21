"use client";
import { useState, type FormEvent } from "react";
import { useQuery } from "@tanstack/react-query";
import { Bookmark, CircleAlert, ExternalLink, RefreshCw, ShieldCheck } from "lucide-react";
import type { Country, Game, Recommendation } from "@/lib/types";
import { moneyToMinor, safeExternalUrl } from "@/lib/api";
import { offersQuery, offerUrl } from "@/lib/regional-offers";
import { OfferQuote } from "./offer-quote";
import { Modal } from "./modal";
import { GameArtwork } from "./game-card";
import { GameFacts } from "./game-facts";
import { gameSources } from "@/lib/game-details";

export function OfferDrawer({
  game,
  country,
  canAlert,
  recommendation,
  onClose,
  onSave,
}: {
  game: Game | null;
  country: Country;
  canAlert: boolean;
  recommendation?: Recommendation;
  onClose: () => void;
  onSave: (game: Game, target: number | null) => Promise<void>;
}) {
  const [target, setTarget] = useState("");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const offers = useQuery({ ...offersQuery(game, country), enabled: Boolean(game) });
  async function save(event: FormEvent) {
    event.preventDefault();
    if (!game) return;
    setError("");
    try {
      const minor = moneyToMinor(target);
      setSaving(true);
      await onSave(game, minor);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "保存失败，请重试。");
    } finally {
      setSaving(false);
    }
  }
  const data = offers.isError ? undefined : offers.data;
  const hasSteamLink =
    game && country === "CN" && data?.offers.some((offer) => offerUrl(offer, game.steam_app_id));
  return (
    <Modal open={Boolean(game)} onClose={onClose} title="游戏详情与报价" drawer>
      {game && (
        <>
          <GameArtwork game={game} className="drawer-art" />
          <div className="drawer-title">
            <span className="eyebrow">{game.genres.join(" / ")}</span>
            <h2>{game.title_zh || game.title}</h2>
            {game.title_zh && game.title !== game.title_zh && <p className="muted">{game.title}</p>}
          </div>
          <p className="detail-description">{game.description}</p>
          <dl className="detail-facts">
            <GameFacts game={game} />
          </dl>
          {recommendation && (
            <section className="detail-section">
              <h3>为什么推荐给你</h3>
              <ul className="reason-list">
                {recommendation.reasons.map((reason, i) => (
                  <li key={i}>
                    <ShieldCheck size={16} />
                    {reason}
                  </li>
                ))}
              </ul>
              {recommendation.tradeoffs.length > 0 && (
                <div className="notice">
                  <CircleAlert size={17} />
                  <div>
                    {recommendation.tradeoffs.map((tradeoff, i) => (
                      <p key={i}>{tradeoff}</p>
                    ))}
                  </div>
                </div>
              )}
            </section>
          )}
          <section className="detail-section">
            <div className="section-heading compact">
              <div>
                <span className="eyebrow">购买前，多核验一步</span>
                <h3>{country === "US" ? "美国地区报价 · USD" : "中国大陆报价 · CNY"}</h3>
              </div>
              <button
                className="icon-button"
                onClick={() => offers.refetch()}
                disabled={offers.isFetching}
                aria-label="刷新报价"
              >
                <RefreshCw size={17} className={offers.isFetching ? "spin" : ""} />
              </button>
            </div>
            {offers.isPending && (
              <div className="loading-block">
                <RefreshCw className="spin" size={22} />
                <p>正在向价格来源查询…</p>
              </div>
            )}
            {offers.isError && (
              <div className="notice error">
                <CircleAlert size={17} />
                <div>
                  <p>{offers.error.message}</p>
                  <button className="text-button" onClick={() => offers.refetch()}>
                    重新查询
                  </button>
                </div>
              </div>
            )}
            {data && (
              <>
                {data.notices.length > 0 && (
                  <div className="notice">
                    <CircleAlert size={16} />
                    <div>
                      {data.notices.map((notice, i) => (
                        <p key={i}>{notice}</p>
                      ))}
                    </div>
                  </div>
                )}
                {!data.supported ? (
                  <div className="empty-price">
                    <h4>当前地区报价未启用</h4>
                    <p>仍可发现与收藏游戏，保存目标价。请在商店核对实际金额。</p>
                  </div>
                ) : data.offers.length === 0 ? (
                  <div className="empty-price">
                    <h4>
                      {data.status === "unavailable" ? "报价来源暂不可用" : "暂未获得有效报价"}
                    </h4>
                    <p>缺少报价无法判断是否免费或在售，请稍后重试或查看商店。</p>
                  </div>
                ) : (
                  <div className="offer-list">
                    {data.offers.map((offer) => (
                      <OfferQuote key={offer.id} offer={offer} appId={game.steam_app_id} />
                    ))}
                  </div>
                )}
              </>
            )}
            {!hasSteamLink && safeExternalUrl(game.store_url) && (
              <a
                className="button button-secondary full store-button"
                href={safeExternalUrl(game.store_url)}
                target="_blank"
                rel="noreferrer noopener"
              >
                打开 Steam 商店 <ExternalLink size={15} />
              </a>
            )}
          </section>
          <section className="detail-section watch-target">
            <h3>把它加入愿望清单</h3>
            <p className="muted">保存目标价，留给下一次购买决定。</p>
            <form onSubmit={save}>
              <label className="sr-only" htmlFor="target-price">
                目标价格
              </label>
              <div className="target-input">
                <span>{country === "US" ? "USD" : "CNY"}</span>
                <input
                  id="target-price"
                  inputMode="decimal"
                  value={target}
                  onChange={(e) => setTarget(e.target.value)}
                  placeholder="目标价，可留空"
                />
              </div>
              <button className="button button-primary" disabled={saving}>
                <Bookmark size={16} />
                {saving ? "保存中…" : "保存目标价"}
              </button>
            </form>
            {error && (
              <p className="error-message" role="alert">
                {error}
              </p>
            )}
            <p className="fine-print">
              {canAlert
                ? "保存后可在“我的收藏”中开启一次性站内提醒，主动查价时检查。不会自动监控或发送邮件。"
                : "当前地区查价提醒暂不可用，仍可保存目标价。"}
            </p>
          </section>
          <section className="detail-section">
            <h3>资料与来源</h3>
            <p className="fine-print">
              只列出有来源支持的合作人数。游戏更新后，模式与人数可能变化，请以当前版本为准。
            </p>
            <ul className="evidence-list">
              {gameSources(game.evidence).map((source, i) => {
                const url = safeExternalUrl(source.url);
                return (
                  <li key={i}>
                    {url ? (
                      <a href={url} target="_blank" rel="noreferrer noopener">
                        {new URL(url).hostname}
                        <ExternalLink size={13} />
                      </a>
                    ) : (
                      <span>来源链接待核验</span>
                    )}
                    <small>
                      {source.observed_at
                        ? `记录于 ${source.observed_at.slice(0, 10)}`
                        : "未提供观测时间"}
                    </small>
                    {source.labels.map((label) => (
                      <p key={label}>{label}</p>
                    ))}
                  </li>
                );
              })}
            </ul>
          </section>
        </>
      )}
    </Modal>
  );
}

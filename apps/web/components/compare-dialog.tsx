"use client";
import { useQueries } from "@tanstack/react-query";
import { ArrowUpRight } from "lucide-react";
import type { Country, Game } from "@/lib/types";
import { safeExternalUrl } from "@/lib/api";
import { offersQuery, offerUrl } from "@/lib/regional-offers";
import { OfferQuote } from "./offer-quote";
import { Modal } from "./modal";
import { GameArtwork } from "./game-card";

export function CompareDialog({
  open,
  games,
  country,
  onClose,
}: {
  open: boolean;
  games: Game[];
  country: Country;
  onClose: () => void;
}) {
  const offers = useQueries({
    queries: games.map((game) => ({ ...offersQuery(game, country), enabled: open })),
  });
  const chinese = { verified: "中文已核验", unsupported: "不支持中文", unknown: "中文待核验" };
  const coop = {
    online: "在线合作",
    local: "本地合作",
    none: "无合作模式",
    unknown: "合作模式待核验",
  };
  return (
    <Modal open={open} onClose={onClose} title="好游戏之间，也可以慢慢选" wide>
      <p className="muted compare-intro">
        观测报价仅供参考，请在商店核对版本、激活地区与结算金额。
      </p>
      <div
        className="compare-grid"
        style={{ gridTemplateColumns: `repeat(${games.length}, minmax(220px, 1fr))` }}
      >
        {games.map((game, index) => {
          const result = offers[index];
          const response = result.isError ? undefined : result.data;
          // Show a single observation without selecting a "best" listing among unverified alternatives.
          const quote = response?.offers.length === 1 ? response.offers[0] : null;
          const hasSteamLink = country === "CN" && quote && offerUrl(quote, game.steam_app_id);
          return (
            <article className="compare-column" key={game.id}>
              <GameArtwork game={game} />
              <h3>{game.title_zh || game.title}</h3>
              <p className="english-title">{game.title}</p>
              <dl>
                <div>
                  <dt>主题与体验</dt>
                  <dd>{game.themes.join(" · ") || "暂无资料"}</dd>
                </div>
                <div>
                  <dt>中文支持</dt>
                  <dd>{chinese[game.chinese_support]}</dd>
                </div>
                <div>
                  <dt>合作模式</dt>
                  <dd>{coop[game.coop]}</dd>
                </div>
                <div>
                  <dt>恐怖元素</dt>
                  <dd>
                    {game.horror === "yes"
                      ? "包含恐怖元素"
                      : game.horror === "no"
                        ? "未标记恐怖元素"
                        : "待核验"}
                  </dd>
                </div>
                <div>
                  <dt>参考游玩时长</dt>
                  <dd>
                    {game.estimated_hours !== null
                      ? `资料估计 ${game.estimated_hours} 小时`
                      : "暂无可靠资料"}
                  </dd>
                </div>
                <div>
                  <dt>{country === "US" ? "美国观测报价 · USD" : "中国大陆观测报价 · CNY"}</dt>
                  <dd>
                    {result.isPending ? (
                      "正在查询…"
                    ) : !response || response.status === "unavailable" ? (
                      "报价暂不可用"
                    ) : !response.supported ? (
                      "当前地区报价未启用"
                    ) : quote ? (
                      <OfferQuote offer={quote} appId={game.steam_app_id} />
                    ) : response.offers.length ? (
                      `${response.offers.length} 条商店报价，请在详情核对版本与激活地区`
                    ) : (
                      "暂无有效报价"
                    )}
                  </dd>
                </div>
              </dl>
              {!hasSteamLink && safeExternalUrl(game.store_url) && (
                <a
                  className="button button-secondary full"
                  href={safeExternalUrl(game.store_url)}
                  target="_blank"
                  rel="noreferrer noopener"
                >
                  官方商店 <ArrowUpRight size={15} />
                </a>
              )}
            </article>
          );
        })}
      </div>
    </Modal>
  );
}

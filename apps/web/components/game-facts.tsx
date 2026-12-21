import { ExternalLink } from "lucide-react";
import { safeExternalUrl } from "@/lib/api";
import { chineseLabel, playModeLabels } from "@/lib/game-details";
import { metadataLabel } from "@/lib/retrieval-labels";
import type { Game } from "@/lib/types";

export function GameSource({ game, compact = false }: { game: Game; compact?: boolean }) {
  const snapshot = game.evidence.find((entry) => entry.field === "catalog_snapshot");
  if (!snapshot) return metadataLabel(game.metadata_status);
  const label = "第三方 Steam 历史快照";
  if (compact) return label;
  const url = safeExternalUrl(snapshot.url);
  const note = snapshot.observed_at ? `${label} · ${snapshot.observed_at.slice(0, 10)}` : label;
  return url ? (
    <a className="snapshot-link" href={url} target="_blank" rel="noreferrer noopener">
      {note} <ExternalLink size={12} aria-hidden="true" />
    </a>
  ) : (
    note
  );
}

export function GameFacts({ game }: { game: Game }) {
  const details = game.details;
  return (
    <>
      <div>
        <dt>游戏模式</dt>
        <dd className="play-modes">
          {playModeLabels(game, true).map((label) => (
            <span key={label}>{label}</span>
          ))}
        </dd>
      </div>
      <div>
        <dt>中文支持</dt>
        <dd>{chineseLabel[game.chinese_support]}</dd>
      </div>
      <div>
        <dt>开发商</dt>
        <dd>{details?.developers.join("、") || "暂无资料"}</dd>
      </div>
      <div>
        <dt>发行商</dt>
        <dd>{details?.publishers.join("、") || "暂无资料"}</dd>
      </div>
      <div>
        <dt>发行日期</dt>
        <dd>{details?.release_date || "待核验"}</dd>
      </div>
      <div>
        <dt>资料来源</dt>
        <dd>
          <GameSource game={game} />
        </dd>
      </div>
    </>
  );
}

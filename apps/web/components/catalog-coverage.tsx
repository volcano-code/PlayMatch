"use client";

import { useQuery } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { CatalogCoverage } from "@/lib/types";

export function CatalogCoveragePanel() {
  const coverage = useQuery({
    queryKey: ["catalog-coverage"],
    queryFn: () => api<CatalogCoverage>("/catalog/coverage"),
    staleTime: 60_000,
  });
  return (
    <section className="notice catalog-coverage" aria-label="目录覆盖与证据范围">
      <div>
        <strong>目录覆盖与证据范围</strong>
        {coverage.isPending ? (
          <p>正在读取实际目录…</p>
        ) : coverage.isError ? (
          <p>
            暂时无法读取覆盖统计，不影响继续浏览。
            <button className="text-button" onClick={() => coverage.refetch()}>
              重试覆盖统计
            </button>
          </p>
        ) : (
          <>
            <dl className="coverage-stats">
              {[
                ["当前目录", coverage.data.total_games],
                ["简体中文", coverage.data.chinese_interface_verified],
                ["单人模式", coverage.data.single_player_verified],
                ["在线合作", coverage.data.online_coop_verified],
                ["本地合作", coverage.data.local_coop_verified],
                ["合作人数有据", coverage.data.party_size_verified],
              ].map(([label, count]) => (
                <div key={label}>
                  <dt>{label}</dt>
                  <dd>{count == null ? "待统计" : `${count} 款`}</dd>
                </div>
              ))}
            </dl>
            <p>
              游戏可计入多种模式，人数单独核验。简体中文含快照语言表记录，界面、字幕和配音请分项核对。
              {coverage.data.horror_unknown} 款游戏的恐怖内容仍待核验。
            </p>
            <p>
              第三方 Steam 历史快照可能与当前版本有差异。
              部分别名和简介由开发助手整理，不是独立玩家评测。购买前请核对版本和地区。
            </p>
          </>
        )}
      </div>
    </section>
  );
}

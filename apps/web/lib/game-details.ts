import type { Evidence, Game, PlayMode } from "./types.ts";

export const chineseLabel = {
  verified: "列有简体中文",
  unsupported: "不支持中文",
  unknown: "中文待核验",
};

// A gap means the intermediate size is unconfirmed, even if larger parties are listed.
function partySizes(counts: number[]) {
  const sorted = [...new Set(counts)].sort((a, b) => a - b);
  const ranges: string[] = [];
  let start = sorted[0];
  for (const [index, count] of sorted.entries()) {
    if (sorted[index + 1] === count + 1) continue;
    ranges.push(start === count ? String(count) : `${start}–${count}`);
    start = sorted[index + 1];
  }
  return ranges.join("、");
}

export function playModeLabels(
  { details, coop, evidence }: Pick<Game, "details" | "coop" | "evidence">,
  showUnknownCounts = false,
): string[] {
  const modes = new Set<PlayMode>(details?.play_modes);
  if (!details) {
    if (coop === "online" || coop === "local") modes.add(coop);
    if (evidence.some((entry) => entry.field === "single_player" && entry.observed_at)) {
      modes.add("single");
    }
  }
  const labels = modes.has("single") ? ["单人"] : [];
  for (const mode of ["online", "local"] as const) {
    if (!modes.has(mode)) continue;
    const label = mode === "online" ? "在线合作" : "本地合作";
    const sizes = details?.party_sizes[mode];
    if (sizes?.length) labels.push(`${label} ${partySizes(sizes)} 人`);
    else labels.push(showUnknownCounts ? `${label} · 人数待核验` : label);
  }
  return labels.length ? labels : [coop === "none" ? "无合作模式" : "模式待核验"];
}

export function gameSources(evidence: Evidence[]) {
  const sources = new Map<string, Pick<Evidence, "url" | "observed_at"> & { labels: string[] }>();
  for (const { url, observed_at, label } of evidence) {
    const key = JSON.stringify([url, observed_at]);
    const source = sources.get(key) ?? { url, observed_at, labels: [] };
    if (!source.labels.includes(label)) source.labels.push(label);
    sources.set(key, source);
  }
  return [...sources.values()];
}

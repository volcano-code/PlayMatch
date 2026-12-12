import { formatMoney } from "./api.ts";
import type { RunReference } from "./run-reference.ts";
import type { Run, RunInput, RunIntent } from "./types.ts";

type Parent = Pick<Run, "id" | "status" | "intent">;
export const MAX_TURNS = 4;

export function followUpTurn(run: Parent, reference: RunReference | null, owner: string | null) {
  const turn = run.intent?.turn;
  if (
    (run.status !== "completed" && run.status !== "partial") ||
    !turn ||
    !Number.isInteger(turn) ||
    turn < 1 ||
    turn > MAX_TURNS ||
    reference?.id !== run.id ||
    reference.owner !== owner ||
    (owner === null && !reference.access_token)
  )
    return null;
  return turn;
}

export function validFollowUp(text: string) {
  const count = Array.from(text.trim()).length;
  return count >= 2 && count <= 300;
}

export function followUpRequest(
  run: Parent,
  reference: RunReference | null,
  owner: string | null,
  text: string,
  release: boolean,
) {
  const turn = followUpTurn(run, reference, owner);
  if (!turn || turn >= MAX_TURNS || !validFollowUp(text)) return null;
  if (release && (run.intent.players ?? 0) <= 1) return null;

  // Omit original filters. The API inherits them from this authorized parent.
  const input: RunInput = { query: text.trim(), parent_run_id: run.id };
  if (release) input.release_player_count = true;
  const headers: Record<string, string> = {};
  if (owner === null && reference?.access_token) headers["X-Run-Token"] = reference.access_token;
  return { input, headers };
}

export function releasePrompt(intent: RunIntent) {
  if (!intent.coop_required) return "只取消人数限制";
  return intent.coop_mode === "local" ? "继续找本地合作游戏" : "继续找在线合作游戏";
}

export function conditionSummary(intent: RunIntent) {
  const conditions = [];
  if (intent.country) conditions.push(intent.country === "CN" ? "中国大陆" : "美国");
  if (typeof intent.budget_minor === "number")
    conditions.push(
      "预算上限 " + formatMoney(intent.budget_minor, intent.country === "CN" ? "CNY" : "USD"),
    );
  if (intent.platform) conditions.push(intent.platform);
  if (intent.chinese_required) conditions.push("支持中文");
  if (intent.single_player_required) conditions.push("单人模式");
  if (intent.coop_required) conditions.push(intent.coop_mode === "local" ? "本地合作" : "在线合作");
  if (intent.players && intent.players > 1) conditions.push(intent.players + " 人");
  if (intent.exclude_horror) conditions.push("排除恐怖内容");
  if (intent.exclude_owned) conditions.push("排除已拥有");
  const themes = intent.themes?.filter((t) => !intent.coop_required || t !== "合作");
  if (themes?.length) conditions.push(themes.join("、"));
  if (intent.excluded_themes?.length) conditions.push("排除" + intent.excluded_themes.join("、"));
  return conditions.join(" · ");
}

export function rankingSummary(intent?: RunIntent) {
  const details = [];
  if (intent?.candidate_source === "sql_semantic_rrf" && intent.query_embedded !== false)
    details.push("大目录语义召回");
  if (intent?.reranker === "evidence_v1")
    details.push(intent.rerank_pool_size === 0 ? "无候选可重排" : "已使用证据重排");
  if (intent?.reranker === "off") details.push("未使用证据重排");
  if (intent?.personalized === true) details.push("已使用偏好排序");
  if (intent?.personalized === false) details.push("未使用偏好排序");
  return details.join(" · ");
}

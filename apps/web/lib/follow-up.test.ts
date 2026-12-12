import assert from "node:assert/strict";
import test from "node:test";
import {
  conditionSummary,
  followUpRequest,
  followUpTurn,
  rankingSummary,
  releasePrompt,
  validFollowUp,
} from "./follow-up.ts";
import type { Run } from "./types.ts";

const ref = {
  id: "12345678-1234-1234-1234-123456789012",
  owner: null,
  access_token: "a".repeat(43),
  saved_at: Date.now(),
};
const parent: Pick<Run, "id" | "intent" | "status"> = {
  id: ref.id,
  status: "partial",
  intent: {
    turn: 1,
    country: "CN",
    budget_minor: 1234,
    exclude_owned: true,
    players: 3,
    coop_required: true,
    coop_mode: "local",
    themes: ["合作", "冒险"],
    excluded_themes: ["生存"],
    chinese_required: true,
    exclude_horror: true,
    platform: "PC",
    search_terms: ["private text"],
  },
};

test("anonymous follow-up sends only the delta and authenticates the parent in a header", () => {
  assert.deepEqual(followUpRequest(parent, ref, null, "  需要中文 ", false), {
    input: { parent_run_id: ref.id, query: "需要中文" },
    headers: { "X-Run-Token": ref.access_token },
  });
  for (const reference of [null, { ...ref, access_token: null }, { ...ref, id: "other" }]) {
    assert.equal(followUpRequest(parent, reference, null, "需要中文", false), null);
  }
});

test("a signed-in follow-up requires the same account and uses no run token", () => {
  const signedIn = { ...ref, owner: "alice", access_token: null };
  assert.deepEqual(
    followUpRequest({ ...parent, status: "completed" }, signedIn, "alice", "剧情冒险", false),
    { input: { parent_run_id: ref.id, query: "剧情冒险" }, headers: {} },
  );
  assert.equal(followUpTurn(parent, ref, "alice"), null);
  assert.equal(followUpTurn(parent, signedIn, "bob"), null);
  assert.equal(followUpTurn(parent, signedIn, null), null);
});

test("only a terminal recommendation with a known turn can be refined, up to four turns", () => {
  for (const status of ["queued", "running", "failed", "cancelled"] as const)
    assert.equal(followUpTurn({ ...parent, status }, ref, null), null);
  assert.equal(followUpTurn({ ...parent, intent: {} }, ref, null), null);
  const last = { ...parent, intent: { turn: 4 as const } };
  assert.equal(followUpTurn(last, ref, null), 4);
  assert.equal(followUpRequest(last, ref, null, "需要中文", false), null);
  assert.ok(followUpRequest({ ...parent, intent: { turn: 3 } }, ref, null, "需要中文", false));
});

test("a follow-up requires 2 to 300 trimmed characters", () => {
  for (const text of ["", " 辣 ", " 🎮 ", "字".repeat(301)]) {
    assert.equal(validFollowUp(text), false);
    assert.equal(followUpRequest(parent, ref, null, text, false), null);
  }
  assert.equal(validFollowUp(" 中文 "), true);
  assert.equal(validFollowUp("字".repeat(300)), true);
});

test("releasing the player count is explicit and keeps local, online or unspecified play", () => {
  const prompt = releasePrompt(parent.intent);
  assert.equal(prompt, "继续找本地合作游戏");
  assert.equal(releasePrompt({ coop_required: true, coop_mode: "online" }), "继续找在线合作游戏");
  assert.equal(releasePrompt({ players: 2 }), "只取消人数限制");
  assert.deepEqual(followUpRequest(parent, ref, null, prompt, true)?.input, {
    query: prompt,
    parent_run_id: ref.id,
    release_player_count: true,
  });
  for (const players of [undefined, null, 1]) {
    assert.equal(
      followUpRequest({ ...parent, intent: { turn: 2, players } }, ref, null, prompt, true),
      null,
    );
  }
});

test("conditions are derived from the server and exclude search and profile data", () => {
  const summary = conditionSummary(parent.intent);
  assert.match(summary, /中国大陆 · 预算上限 CNY\s*12\.34 · PC · 支持中文 · 本地合作 · 3 人/);
  assert.match(summary, /排除恐怖内容 · 排除已拥有 · 冒险 · 排除生存/);
  assert.doesNotMatch(summary, /private/);
  assert.match(conditionSummary({ country: "US", budget_minor: 0 }), /USD\s*0\.00/);
});

test("reports only actual ranking and candidate generation, never inferred from flags", () => {
  assert.equal(rankingSummary({ rerank: true, personalize: true }), "");
  assert.equal(
    rankingSummary({
      candidate_source: "sql_semantic_rrf",
      query_embedded: false,
      reranker: "evidence_v1",
      rerank_pool_size: 0,
    }),
    "无候选可重排",
  );
  assert.equal(
    rankingSummary({ reranker: "off", personalized: false }),
    "未使用证据重排 · 未使用偏好排序",
  );
  assert.equal(
    rankingSummary({
      reranker: "evidence_v1",
      personalized: true,
      candidate_source: "sql_semantic_rrf",
    }),
    "大目录语义召回 · 已使用证据重排 · 已使用偏好排序",
  );
});

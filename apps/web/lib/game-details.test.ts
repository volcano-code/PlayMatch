import assert from "node:assert/strict";
import test from "node:test";
import { gameSources, playModeLabels } from "./game-details.ts";
import type { GameDetails } from "./types.ts";

const details: GameDetails = {
  developers: [],
  publishers: [],
  release_date: null,
  play_modes: ["online", "single", "local"],
  party_sizes: { online: [2, 3, 4, 5, 6, 7, 8] },
};
const single = {
  url: "https://example.org/game",
  label: "单人模式",
  field: "single_player",
  observed_at: "2026-12-20T00:00:00Z",
};

test("online and local modes remain distinct, even with only one confirmed party size list", () => {
  const game = { details, coop: "online" as const, evidence: [] };
  assert.deepEqual(playModeLabels(game), ["单人", "在线合作 2–8 人", "本地合作"]);
  assert.deepEqual(playModeLabels(game, true), [
    "单人",
    "在线合作 2–8 人",
    "本地合作 · 人数待核验",
  ]);
});

test("only contiguous confirmed counts become ranges, and lists stay untouched", () => {
  const online = [4, 3, 2, 2, 6, 8, 9];
  assert.deepEqual(
    playModeLabels({
      details: { ...details, party_sizes: { online, local: [2] } },
      coop: "online",
      evidence: [],
    }),
    ["单人", "在线合作 2–4、6、8–9 人", "本地合作 2 人"],
  );
  assert.deepEqual(online, [4, 3, 2, 2, 6, 8, 9]);
});

test("legacy records preserve dated solo evidence, never infer players or solo from coop", () => {
  assert.deepEqual(playModeLabels({ details: null, coop: "online", evidence: [single] }, true), [
    "单人",
    "在线合作 · 人数待核验",
  ]);
  assert.deepEqual(playModeLabels({ coop: "none", evidence: [] }), ["无合作模式"]);
  assert.deepEqual(
    playModeLabels({ coop: "unknown", evidence: [{ ...single, observed_at: null }] }),
    ["模式待核验"],
  );
});

test("a shared source retains every linked field, date and distinct observation", () => {
  const snapshot = { ...single, field: "catalog_snapshot", label: "历史快照" };
  const old = { ...single, observed_at: null };
  assert.deepEqual(gameSources([snapshot, single, old]), [
    { url: single.url, observed_at: single.observed_at, labels: ["历史快照", "单人模式"] },
    { url: old.url, observed_at: null, labels: ["单人模式"] },
  ]);
});

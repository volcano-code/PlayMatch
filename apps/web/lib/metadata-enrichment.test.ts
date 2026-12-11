import assert from "node:assert/strict";
import test from "node:test";
import {
  metadataCoverage,
  metadataDuration,
  metadataProviderLabel,
  metadataReasonRows,
  metadataStatusLabel,
} from "./metadata-enrichment.ts";

test("configured, disabled and unknown states do not claim complete coverage", () => {
  assert.match(metadataStatusLabel("disabled"), /未启用/);
  assert.match(metadataStatusLabel("not_configured"), /缺少/);
  assert.match(metadataStatusLabel("unexpected"), /未知/);
});
test("a recent successful batch is not full catalog completion", () => {
  assert.match(metadataStatusLabel("ready"), /不代表全库/);
  assert.match(metadataStatusLabel("processing"), /一个补全批次/);
});

test("field coverage uses accepted processing observations and leaves an empty denominator unknown", () => {
  assert.equal(metadataCoverage(2, 3), "2 / 3（66.7%）");
  assert.equal(metadataCoverage(0, 3), "0 / 3（0%）");
  assert.equal(metadataCoverage(0, 0), "无通过观测，无法计算");
  assert.equal(metadataDuration(null), "暂无观测");
  assert.equal(metadataDuration(0), "0 毫秒");
  assert.equal(metadataDuration(1250), "1.25 秒");
});

test("provider and reason display never exposes unrecognized upstream text", () => {
  assert.equal(metadataProviderLabel("steam_store"), "Steam Store");
  assert.equal(metadataProviderLabel("future-provider-sensitive-text"), "资料源未报告");
  const rows = metadataReasonRows({
    "request:rate_limited": 2,
    "record:identity_conflict": 3,
    "request:future-code-sensitive-text": 4,
    "record:another-future-code": 5,
    "unknown:raw-upstream-body": 1,
    "request:timeout": 0,
  });
  assert.deepEqual(Object.fromEntries(rows), {
    其他已分类原因: 10,
    "请求：上游限流": 2,
    "资料：身份不一致": 3,
  });
  assert.doesNotMatch(JSON.stringify(rows), /sensitive|upstream|future/);
});

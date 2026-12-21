import test from "node:test";
import assert from "node:assert/strict";
import {
  alertStateLabel,
  priceCheckLabel,
  notificationUrl,
  alertConsent,
  priceAlertScope,
  receiptUrl,
} from "./notification-labels.ts";
import type { NotificationItem, PriceAlertCapabilities } from "./types.ts";

test("scope never implies background monitoring or verified purchase eligibility", () => {
  for (const country of ["CN", "US"] as const) {
    const scope = priceAlertScope(country);
    assert.match(scope, /不持续抓价、不发送邮件/);
    assert.match(scope, /版本与激活资格未核验/);
    assert.match(scope, /最多提醒一次/);
    assert.match(scope, country === "CN" ? /Steam.*CNY/ : /CheapShark.*USD/);
    assert.doesNotMatch(scope, country === "CN" ? /USD/ : /CNY/);
  }
});
test("pending is not delivered and unknown is not a success", () => {
  assert.match(alertStateLabel("pending"), /待投递/);
  assert.match(priceCheckLabel("queued"), /尚未确认投递/);
  assert.match(priceCheckLabel("future-success"), /尚未确认/);
  assert.match(alertStateLabel(null), /待确认/);
});
test("price failure does not masquerade as free or within-budget", () => {
  assert.match(priceCheckLabel("no_qualifying_offers"), /没有把缺价当作免费/);
  assert.match(priceCheckLabel("unsupported"), /没有进行汇率换算/);
  assert.match(priceCheckLabel("save_failed"), /不能确认/);
});
test("only a single CheapShark redirect parameter is a notification link", () => {
  assert.equal(
    notificationUrl("https://www.cheapshark.com/redirect?dealID=test"),
    "https://www.cheapshark.com/redirect?dealID=test",
  );
  for (const url of [
    "javascript:alert(1)",
    "https://evil.invalid",
    "https://www.cheapshark.com.evil.invalid/redirect?dealID=x",
    "https://user:pass@www.cheapshark.com/redirect?dealID=x",
    "https://www.cheapshark.com/redirect?dealID=x&dealID=y",
    "https://www.cheapshark.com/redirect?dealID=x&token=secret",
    "https://www.cheapshark.com/redirect?dealID=x#foo",
  ])
    assert.equal(notificationUrl(url), undefined);
});

const versions = { CN: "observed-cny-inapp-v1", US: "observed-usd-inapp-v1" };
const regions: PriceAlertCapabilities = {
  supported_price_countries: ["US", "CN"],
  consent_version: versions.US,
  consent_versions: versions,
};

test("consent requires a known version and a supported market, preserving US-only clients", () => {
  assert.equal(alertConsent(regions, "CN"), versions.CN);
  assert.equal(alertConsent(regions, "US"), versions.US);
  assert.equal(alertConsent({ ...regions, consent_versions: undefined }, "US"), versions.US);
  for (const disabled of [
    undefined,
    { ...regions, supported_price_countries: ["US"] } as PriceAlertCapabilities,
    { ...regions, consent_versions: undefined },
    { ...regions, consent_versions: { CN: versions.US } },
    { ...regions, consent_versions: { CN: "observed-cny-inapp-v2" } },
  ]) {
    assert.equal(alertConsent(disabled, "CN"), undefined);
  }
});

test("CNY notifications link only to their exact native Steam app and market", () => {
  const receipt: NotificationItem["payload"] = {
    kind: "observed_target_price",
    game_id: "steam-42",
    game_title: "Synthetic",
    country: "CN",
    currency: "CNY",
    provider: "steam_store",
    store: "Steam",
    steam_app_id: 42,
    offer_url: "https://store.steampowered.com/app/42/?cc=cn",
    price_minor: 0,
    target_minor: 0,
    observed_at: "2026-01-01T10:12:11Z",
    source_updated_at: null,
    purchase_eligibility: "not_verified",
    edition_scope: "app",
    package_id: null,
  };
  assert.equal(receiptUrl(receipt), receipt.offer_url);
  assert.equal(
    receiptUrl({ ...receipt, edition_scope: "package", package_id: 25 }),
    receipt.offer_url,
  );
  for (const patch of [
    { offer_url: "https://store.steampowered.com/app/42/?cc=us" },
    { offer_url: receipt.offer_url + "&redirect=foo" },
    { offer_url: "https://www.cheapshark.com/redirect?dealID=sample" },
    { steam_app_id: 43 },
    { steam_app_id: null },
    { country: "US" },
    { currency: "USD" },
    { provider: "cheapshark" },
  ]) {
    assert.equal(receiptUrl({ ...receipt, ...patch } as NotificationItem["payload"]), undefined);
  }
});

import test from "node:test";
import assert from "node:assert/strict";
import { formatMoney } from "./api.ts";
import {
  activationLabel,
  checkOffers,
  editionLabel,
  offerUrl,
  offersQuery,
} from "./regional-offers.ts";
import type { Offer, OfferResponse } from "./types.ts";

const game = { id: "fixture", steam_app_id: 42 };
const quote: Offer = {
  id: "sample",
  country: "CN",
  currency: "CNY",
  provider: "steam_store",
  store: "Steam",
  edition: "Synthetic game",
  edition_scope: "app",
  package_id: null,
  activation_status: "unknown",
  eligible_for_best: false,
  price_minor: 2688,
  regular_price_minor: 3888,
  fetched_at: "2026-01-01T10:20:30Z",
  source_updated_at: null,
  url: "https://store.steampowered.com/app/42/?cc=cn",
};

const data: OfferResponse = {
  game_id: game.id,
  steam_app_id: game.steam_app_id,
  country: quote.country,
  provider: quote.provider,
  supported: true,
  currency: quote.currency,
  status: "partial",
  best_offer_id: null,
  fetched_at: quote.fetched_at,
  offers: [quote],
  notices: [],
};

test("CN displays native fen, never a USD conversion or a quote for a different request", () => {
  const result = checkOffers(data, game, "CN");
  assert.match(formatMoney(result.offers[0].price_minor, quote.currency), /^CNY\s*26\.88$/);
  assert.notDeepEqual(offersQuery(game, "US").queryKey, offersQuery(game, "CN").queryKey);
  for (const patch of [
    { game_id: "another" },
    { steam_app_id: 43 },
    { country: "US" },
    { provider: "cheapshark" },
    { currency: "USD" },
    { status: "unavailable" },
    { supported: false },
    { offers: [{ ...quote, currency: "USD" }] },
    { offers: [{ ...quote, country: "US" }] },
    { offers: [{ ...quote, price_minor: null }] },
    { offers: [{ ...quote, price_minor: 26.88 }] },
    { offers: [{ ...quote, price_minor: -1 }] },
    { offers: [{ ...quote, regular_price_minor: 1 }] },
  ]) {
    assert.throws(
      () => checkOffers({ ...data, ...patch } as OfferResponse, game, "CN"),
      /报价与所选游戏或地区不符/,
    );
  }
});

test("edition evidence and activation evidence remain independent", () => {
  assert.match(editionLabel(quote), /应用页报价，具体版本待核验/);
  assert.equal(
    editionLabel({ ...quote, edition_scope: "package", package_id: 13 }),
    "已匹配购买包 #13",
  );
  assert.match(editionLabel({ ...quote, edition_scope: "package" }), /待核验/);
  assert.match(editionLabel({ ...quote, edition_scope: "listing" }), /商店条目/);
  assert.equal(activationLabel("unknown"), "激活地区待核验");
  assert.equal(activationLabel("verified"), "激活地区已核验");
  assert.equal(activationLabel("unsupported"), "不支持在该地区激活");
});

test("only link the matching regional Steam page or a single CheapShark redirect", () => {
  assert.equal(offerUrl(quote, 42), quote.url);
  assert.equal(offerUrl(quote, 43), undefined);
  for (const url of [
    quote.url + "&token=test",
    quote.url.replace("cn", "us"),
    "https://other.invalid",
    "javascript:alert(0)",
  ])
    assert.equal(offerUrl({ ...quote, url }, 42), undefined);
  const url = "https://www.cheapshark.com/redirect?dealID=fixture";
  assert.equal(offerUrl({ ...quote, provider: "cheapshark", url }, 42), url);
  assert.equal(offerUrl({ ...quote, provider: "cheapshark" }, 42), undefined);
});

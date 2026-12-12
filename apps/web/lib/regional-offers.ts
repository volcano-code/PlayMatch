import { api } from "./api.ts";
import { notificationUrl } from "./notification-labels.ts";
import type { Country, Game, Offer, OfferResponse } from "./types.ts";

type GameIdentity = Pick<Game, "id" | "steam_app_id">;

export function editionLabel(offer: Offer) {
  if (
    offer.edition_scope === "package" &&
    offer.package_id !== null &&
    Number.isSafeInteger(offer.package_id) &&
    offer.package_id > 0
  )
    return `已匹配购买包 #${offer.package_id}`;
  if (offer.edition_scope === "app") return "应用页报价，具体版本待核验";
  return "商店条目，具体版本待核验";
}

export function activationLabel(status: Offer["activation_status"]) {
  if (status === "unsupported") return "不支持在该地区激活";
  if (status === "verified") return "激活地区已核验";
  return "激活地区待核验";
}

export function offerUrl(offer: Offer, appId: number) {
  if (offer.provider === "cheapshark") return notificationUrl(offer.url);
  const expected = `https://store.steampowered.com/app/${appId}/?cc=cn`;
  return offer.url === expected ? expected : undefined;
}

// Keep the drawer and comparison tied to the same game, store region and native currency.
export function checkOffers(data: OfferResponse, game: GameIdentity, country: Country) {
  const currency = country === "CN" ? "CNY" : "USD";
  const provider = country === "CN" ? "steam_store" : "cheapshark";
  if (
    data.game_id !== game.id ||
    data.country !== country ||
    data.steam_app_id !== game.steam_app_id ||
    data.provider !== provider ||
    data.currency !== (data.supported ? currency : null) ||
    (data.offers.length > 0 && (!data.supported || !["ok", "partial"].includes(data.status))) ||
    data.offers.some(
      (offer) =>
        offer.country !== country ||
        offer.currency !== currency ||
        offer.provider !== provider ||
        !Number.isSafeInteger(offer.price_minor) ||
        offer.price_minor < 0 ||
        !Number.isSafeInteger(offer.regular_price_minor) ||
        offer.regular_price_minor < offer.price_minor,
    )
  ) {
    throw new Error("报价与所选游戏或地区不符，请重新查询。");
  }
  return data;
}

export function offersQuery(game: GameIdentity | null, country: Country) {
  return {
    queryKey: ["offers", game?.id, game?.steam_app_id, country],
    queryFn: async () => {
      if (!game) throw new Error("请先选择游戏。");
      const data = await api<OfferResponse>(
        `/games/${encodeURIComponent(game.id)}/offers?country=${country}`,
      );
      return checkOffers(data, game, country);
    },
    retry: false,
    refetchOnReconnect: false,
    staleTime: 60_000,
  };
}

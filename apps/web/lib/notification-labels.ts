import type { Country, NotificationItem, PriceAlertCapabilities } from "./types.ts";

const consentVersions = { US: "observed-usd-inapp-v1", CN: "observed-cny-inapp-v1" } as const;

export function alertConsent(rules: PriceAlertCapabilities | undefined, country: Country) {
  if (!rules?.supported_price_countries?.includes(country)) return undefined;
  // Only the original US rule had a single, unscoped consent version.
  const version =
    country === "US" && rules.consent_versions === undefined
      ? rules.consent_version
      : rules.consent_versions?.[country];
  return version === consentVersions[country] ? version : undefined;
}

export function priceAlertScope(country: Country) {
  const source = country === "CN" ? "Steam 商店中国区 CNY" : "CheapShark 美国区 USD";
  return `我同意主动查价时检查 ${source} 报价。达到或低于目标价时，每次开启最多提醒一次。版本与激活资格未核验。不持续抓价、不发送邮件。`;
}

export function steamObservationUrl(value: string, appId: number | null) {
  if (!appId || !Number.isSafeInteger(appId) || appId <= 0) return undefined;
  return value === `https://store.steampowered.com/app/${appId}/?cc=cn` ? value : undefined;
}

export function receiptUrl(receipt: NotificationItem["payload"]) {
  if (
    receipt.country === "CN" &&
    receipt.currency === "CNY" &&
    receipt.provider === "steam_store"
  ) {
    return steamObservationUrl(receipt.offer_url, receipt.steam_app_id);
  }
  if (
    receipt.country === "US" &&
    receipt.currency === "USD" &&
    (receipt.provider === "cheapshark" || receipt.provider === undefined)
  ) {
    return notificationUrl(receipt.offer_url);
  }
  return undefined;
}

export function alertStateLabel(state: unknown): string {
  switch (state) {
    case "off":
      return "查价提醒未开启";
    case "armed":
      return "已开启 · 等待你主动查价";
    case "pending":
      return "通知待投递 · 可关闭以阻止尚未提交的通知";
    case "notified":
      return "已生成站内通知 · 本次提醒已结束";
    case "failed":
      return "通知失败或已过期 · 可重新确认开启";
    default:
      return "提醒状态待确认";
  }
}

export function priceCheckLabel(value: unknown): string {
  switch (value) {
    case "queued":
      return "报价已达到目标，站内通知已排队，尚未确认投递。";
    case "above_target":
      return "本次报价高于目标价，未生成通知。可稍后再查。";
    case "no_qualifying_offers":
      return "本次没有符合提醒范围的有效观测报价；没有把缺价当作免费。";
    case "unavailable":
      return "报价源暂不可用，未生成通知；提醒保持开启。";
    case "stale":
      return "设置已变化或本次报价已过期，未生成通知，请刷新后再查。";
    case "unsupported":
      return "本次地区或币种不在提醒范围内，没有进行汇率换算。";
    case "already_triggered":
      return "本次提醒已处理，不会重复生成通知。";
    case "disabled":
      return "提醒未开启或已关闭，未生成通知。";
    case "save_failed":
      return "报价已返回，但提醒记录保存失败；不能确认通知已排队，请稍后重试。";
    default:
      return "提醒结果尚未确认，请刷新状态；不会把未知状态视为成功。";
  }
}

export function notificationUrl(value: string): string | undefined {
  try {
    const url = new URL(value);
    const keys = [...url.searchParams.keys()];
    if (
      url.protocol !== "https:" ||
      url.host !== "www.cheapshark.com" ||
      url.username ||
      url.password ||
      url.pathname !== "/redirect" ||
      url.hash ||
      keys.length !== 1 ||
      keys[0] !== "dealID" ||
      !url.searchParams.get("dealID") ||
      /\s/.test(value)
    )
      return undefined;
    return url.href;
  } catch {
    return undefined;
  }
}

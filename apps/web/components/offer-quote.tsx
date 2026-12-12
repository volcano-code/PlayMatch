import { ArrowUpRight, Clock3 } from "lucide-react";
import { formatMoney, readableTime } from "@/lib/api";
import { activationLabel, editionLabel, offerUrl } from "@/lib/regional-offers";
import type { Offer } from "@/lib/types";

export function OfferQuote({ offer, appId }: { offer: Offer; appId: number }) {
  const url = offerUrl(offer, appId);
  const store = offer.provider === "steam_store" ? "Steam 商店" : offer.store;
  return (
    <div className="offer-row">
      <div className="offer-price">
        <strong>{formatMoney(offer.price_minor, offer.currency)}</strong>
        {offer.regular_price_minor > offer.price_minor && (
          <del>{formatMoney(offer.regular_price_minor, offer.currency)}</del>
        )}
      </div>
      <div className="offer-store">
        {url ? (
          <a className="offer-link" href={url} target="_blank" rel="noreferrer noopener">
            {store} <ArrowUpRight size={15} />
          </a>
        ) : (
          <strong>{store}</strong>
        )}
        <span>{offer.edition}</span>
        <span>{editionLabel(offer)}</span>
        <span className={offer.activation_status === "unsupported" ? "error-message" : ""}>
          {activationLabel(offer.activation_status)}
        </span>
      </div>
      <div className="offer-source">
        <span>
          {offer.provider === "cheapshark" ? "CheapShark · " : ""}AppID {appId}
        </span>
        <span>
          <Clock3 size={12} aria-hidden="true" />
          查询于 <time dateTime={offer.fetched_at}>{readableTime(offer.fetched_at)}</time>
        </span>
        {offer.source_updated_at && (
          <span>
            来源更新于{" "}
            <time dateTime={offer.source_updated_at}>{readableTime(offer.source_updated_at)}</time>
          </span>
        )}
      </div>
    </div>
  );
}

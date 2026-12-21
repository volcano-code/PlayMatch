"use client";
import { useEffect, useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { OfferResponse, WatchItem } from "@/lib/types";
import { alertStateLabel, priceCheckLabel, priceAlertScope } from "@/lib/notification-labels";

export function PriceAlertControls({
  item,
  ownerId,
  version,
}: {
  item: WatchItem;
  ownerId: string;
  version?: string;
}) {
  const client = useQueryClient();
  const [consent, setConsent] = useState(false);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const alive = useRef(true);
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);
  const state = item.alert;
  if (!state) return null;
  const currency = item.country === "CN" ? "CNY" : "USD";
  const available = Boolean(version) && item.currency === currency && item.target_minor !== null;
  const canCheck = available && state.state === "armed" && state.consent_version === version;
  const needsConsent = ["off", "notified", "failed"].includes(state.state);

  async function action(kind: "enable" | "disable" | "check") {
    if (kind === "enable" && (!available || !consent)) return;
    if (kind === "check" && !canCheck) return;
    setBusy(true);
    setConsent(false);
    setMessage("");
    try {
      if (kind === "check") {
        const result = await api<OfferResponse>(
          `/watchlist/${encodeURIComponent(item.game.id)}/check`,
          { method: "POST" },
        );
        if (alive.current) setMessage(priceCheckLabel(result.alert_evaluation));
      } else {
        await api(`/watchlist/${encodeURIComponent(item.game.id)}/alert`, {
          method: "PUT",
          body: JSON.stringify({
            enabled: kind === "enable",
            expected_version: state.version,
            consent_version: kind === "enable" ? version : null,
          }),
        });
      }
    } catch (error) {
      if (alive.current)
        setMessage(error instanceof Error ? error.message : "操作尚未确认，请刷新状态。");
    } finally {
      // Refetch even on an ambiguous network failure; never assume mutation failed.
      if (alive.current) {
        setBusy(false);
        await client.invalidateQueries({ queryKey: ["watchlist", ownerId] });
        await client.invalidateQueries({ queryKey: ["notifications", ownerId] });
      }
    }
  }
  return (
    <section
      className="price-alert-controls"
      aria-label={`${item.game.title_zh || item.game.title} 查价提醒`}
    >
      <p className="alert-state" role="status">
        {state.state === "armed" && !canCheck
          ? "已授权 · 当前无法检查报价"
          : alertStateLabel(state.state)}
      </p>
      {!available && (
        <p className="fine-print">
          {item.target_minor === null
            ? `请在详情中设置 ${currency} 目标价。`
            : `${currency} 查价提醒暂不可用，已保存的目标价不受影响。`}
        </p>
      )}
      {needsConsent && available && (
        <>
          <label className="alert-consent">
            <input
              type="checkbox"
              checked={consent}
              onChange={(event) => setConsent(event.target.checked)}
              disabled={busy}
            />
            <span>{priceAlertScope(item.country)}</span>
          </label>
          <button
            className="button button-secondary"
            disabled={!consent || busy}
            onClick={() => action("enable")}
          >
            开启查价提醒
          </button>
        </>
      )}
      {(state.state === "armed" || state.state === "pending") && (
        <div className="watch-actions">
          {canCheck && (
            <button
              className="button button-secondary"
              disabled={busy}
              onClick={() => action("check")}
            >
              查价并检查提醒
            </button>
          )}
          <button className="text-button" disabled={busy} onClick={() => action("disable")}>
            关闭查价提醒
          </button>
        </div>
      )}
      {message && state.state !== "notified" && state.state !== "failed" && (
        <p className="fine-print" role="status">
          {message}
        </p>
      )}
    </section>
  );
}

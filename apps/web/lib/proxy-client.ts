import { timingSafeEqual } from "node:crypto";
import { isIP } from "node:net";

// Server-only. The gateway replaces both fields. Never forward the browser's
// X-Forwarded-For chain or attach a deployment secret to a configurable host.
export function forwardGatewayIdentity(
  secret: string | undefined,
  upstream: URL,
  incoming: Headers,
  outgoing: Headers,
): boolean {
  if (!secret) return true; // Local development uses the API's socket peer.
  const token = incoming.get("x-playmatch-gateway") ?? "";
  const ip = incoming.get("x-playmatch-client-ip") ?? "";
  if (
    upstream.origin !== "http://api:8000" ||
    !upstream.pathname.startsWith("/api/v1/") ||
    upstream.username ||
    upstream.password ||
    !/^[a-zA-Z0-9_-]{32,128}$/.test(secret) ||
    Buffer.byteLength(token) !== secret.length ||
    !timingSafeEqual(Buffer.from(token), Buffer.from(secret)) ||
    !isIP(ip) ||
    ip.includes("%")
  )
    return false;
  outgoing.set("x-playmatch-gateway", secret);
  outgoing.set("x-playmatch-client-ip", ip);
  return true;
}

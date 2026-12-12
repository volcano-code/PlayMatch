import assert from "node:assert/strict";
import { randomBytes } from "node:crypto";
import test from "node:test";
import { forwardGatewayIdentity } from "./proxy-client.ts";

const secret = randomBytes(32).toString("hex");
const endpoint = new URL("http://api:8000/api/v1/auth/me");
function headers(ip = "192.0.2.17", token = secret) {
  return new Headers({
    "x-playmatch-gateway": token,
    "x-playmatch-client-ip": ip,
    "x-forwarded-for": "192.0.2.99",
    forwarded: "for=192.0.2.40",
  });
}

test("local proxy ignores all client identity fields", () => {
  const out = new Headers();
  assert.ok(forwardGatewayIdentity(undefined, endpoint, headers(), out));
  assert.equal([...out].length, 0);
});

test("only the gateway authenticated address is passed to the fixed API", () => {
  for (const ip of ["192.0.2.17", "2001:db8::1"]) {
    const out = new Headers();
    assert.ok(forwardGatewayIdentity(secret, endpoint, headers(ip), out));
    assert.equal(out.get("x-playmatch-client-ip"), ip);
    assert.ok(out.get("x-playmatch-gateway") === secret);
    assert.equal([...out].length, 2);
  }
});

test("invalid, missing and ambiguous identities are rejected before forwarding", () => {
  const duplicate = headers();
  duplicate.append("x-playmatch-gateway", secret);
  for (const inbound of [
    new Headers(),
    duplicate,
    headers(undefined, "x".repeat(secret.length)),
    headers(undefined, "é".repeat(secret.length)),
    headers("192.0.2.1, 192.0.2.2"),
    headers("192.0.2.1:1234"),
    headers("fe80::1%1"),
    headers("127.1"),
  ]) {
    const out = new Headers();
    assert.equal(forwardGatewayIdentity(secret, endpoint, inbound, out), false);
    assert.equal([...out].length, 0);
  }
});

test("the gateway secret never accompanies external or non-API requests", () => {
  for (const url of [
    "http://api:8000/",
    "http://api:8000/api/v2/auth/me",
    "http://api:8001/api/v1/auth/me",
    "http://external.example/api/v1/auth/me",
  ]) {
    const out = new Headers();
    assert.equal(forwardGatewayIdentity(secret, new URL(url), headers(), out), false);
    assert.equal([...out].length, 0);
  }
});

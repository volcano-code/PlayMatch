"""Exercise gateway identity with two synthetic peers in the disposable TLS stack."""

import json
from urllib.parse import urlsplit

# Execute from another container on the private Compose network. This process
# receives a public test CA and the expected TLS hostname, no session or secret.
_SECOND_CLIENT = """
import json, ssl, sys
import httpx

authority, hostname, path, ca = json.load(sys.stdin)
headers = {"Host": authority, "X-PlayMatch-Client-IP": "192.0.2.11",
           "X-PlayMatch-Gateway": "untrusted", "X-Forwarded-For": "192.0.2.12"}
with httpx.Client(verify=ssl.create_default_context(cadata=ca), trust_env=False) as client:
    api = client.get("http://api:8000" + path, headers=headers)
    web = client.get("http://web:3000" + path, headers=headers)
    gateway = client.get("https://gateway" + path, headers=headers,
                         extensions={"sni_hostname": hostname})
    print(json.dumps([api.status_code, web.status_code, gateway.status_code]))
"""


def check_client_limits(compose, client, origin, chain):
    # Refuse to run the quota drill against an enabled price provider.
    regions = client.get("/api/v1/capabilities").raise_for_status().json()["pricing_regions"]
    if regions["CN"]["enabled"] is not False:
        raise RuntimeError("Disable Steam CN prices before the offline quota drill")
    games = client.get("/api/v1/games?limit=1").raise_for_status().json()
    path = f"/api/v1/games/{games['items'][0]['id']}/offers?country=CN"
    for index in range(1, 32):
        synthetic = f"192.0.2.{index}"
        response = client.get(
            path,
            headers={
                "Forwarded": "for=" + synthetic,
                "X-Forwarded-For": synthetic,
                "X-PlayMatch-Client-IP": synthetic,
                "X-PlayMatch-Gateway": "untrusted",
            },
        )
        if {"x-playmatch-gateway", "x-playmatch-client-ip"}.intersection(response.headers):
            raise RuntimeError("Internal gateway headers in response")
        if index <= 30:
            if response.status_code != 200 or response.json()["status"] != "unsupported":
                raise RuntimeError("Unexpected offline price response")
        elif response.status_code != 429 or not 1 <= int(response.headers["retry-after"]) <= 60:
            raise RuntimeError("One gateway peer did not exhaust its price quota")

    url = urlsplit(origin)
    second = compose(
        "exec",
        "-T",
        "worker",
        "python",
        "-c",
        _SECOND_CLIENT,
        input=json.dumps([url.netloc, url.hostname, path, chain.read_text()]),
        text=True,
        capture_output=True,
    )
    if json.loads(second.stdout) != [403, 403, 200]:
        raise RuntimeError("Direct access or second gateway client's quota differed from expected")
    print("Two HTTPS client quotas and direct peer checks passed", flush=True)

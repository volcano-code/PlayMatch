"""Exercise an isolated TLS deployment on loopback with only synthetic data."""

import argparse
import json
import os
import secrets
import socket
import ssl
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.backup_postgres import check_heartbeats, drill  # noqa: E402
from scripts.check_production import check, compose_command  # noqa: E402
from scripts.smoke_client_limits import check_client_limits  # noqa: E402


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def configure(folder):
    chain = folder / "fullchain.pem"
    key = folder / "privkey.pem"
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-days",
            "1",
            "-subj",
            "/CN=127.0.0.1",
            "-addext",
            "subjectAltName=IP:127.0.0.1",
            "-keyout",
            str(key),
            "-out",
            str(chain),
        ],
        check=True,
        capture_output=True,
    )
    key.chmod(0o600)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    authority = f"127.0.0.1:{port}"
    env_file = folder / "deployment.env"
    env_file.touch(mode=0o600)
    env_file.write_text(
        "STEAM_CN_PRICES_ENABLED=false\n"
        f"POSTGRES_PASSWORD={secrets.token_hex(24)}\n"
        f"PLAYMATCH_PROXY_SECRET={secrets.token_hex(32)}\n"
        f"PLAYMATCH_PUBLIC_AUTHORITY={authority}\n"
        f"PLAYMATCH_TLS_DIR={folder}\n"
        f"PLAYMATCH_BIND_IP=127.0.0.1\nPLAYMATCH_HTTPS_PORT={port}\n"
    )
    result = check(env_file, chain)
    require(result["loopback_only"], "Smoke deployment must be loopback only")
    return env_file, f"https://{authority}", ssl.create_default_context(cafile=str(chain))


def probe(compose, *, ready, queued):
    code = """
import httpx, json
with httpx.Client(base_url='http://127.0.0.1:8000', trust_env=False) as client:
    live = client.get('/health')
    result = client.get('/readyz')
    metrics = client.get('/metrics')
    metrics.raise_for_status()
    print(json.dumps([live.status_code, result.status_code, result.json(), metrics.text]))
"""
    output = compose("exec", "-T", "api", "python", "-c", code, capture_output=True)
    live, status, flags, metrics = json.loads(output.stdout)
    require(live == 200 and status == (200 if ready else 503), "Unexpected readiness status")
    require(
        flags["worker"] is ready and all(flags[k] for k in ("database", "schema", "catalog")),
        "Unexpected dependency flags",
    )
    for name, count in (
        ("ready", int(ready)),
        ("workers_active", int(ready)),
        ("runs_queued", queued),
    ):
        require(f"playmatch_{name} {count}" in metrics.splitlines(), f"Unexpected {name} gauge")


def register(client, origin):
    home = client.get("/")
    require(home.status_code == 200 and "strict-transport-security" in home.headers, "HTTPS home")
    require(client.get("/", headers={"Host": "wrong.invalid"}).status_code == 421, "Host check")
    for route in ("/health", "/readyz", "/metrics"):
        require(client.get(route).status_code == 404, "Internal probe exposed")
    caps = client.get("/api/v1/capabilities").raise_for_status().json()
    require(caps["execution_mode"] == "durable_sql_external", "Missing external worker")
    data = {"email": "drill@example.com", "password": secrets.token_hex(16)}
    path = "/api/v1/auth/register"
    denied = client.post(path, json=data, headers={"Origin": "https://wrong.invalid"})
    require(denied.status_code == 403, "Cross-origin write allowed")
    response = client.post(path, json=data, headers={"Origin": origin})
    require(response.status_code == 201, "Registration failed")
    cookie = response.headers["set-cookie"].lower().split("; ")
    require({"httponly", "secure", "samesite=lax"}.issubset(cookie), "Session flags")
    require(client.get("/api/v1/auth/me").status_code == 200, "Session cookie not accepted")


def queue_and_recover(client, compose, origin):
    compose("pause", "worker")
    paused = True
    try:
        time.sleep(32)  # Let the final 30-second heartbeat expire.
        response = client.post(
            "/api/v1/runs",
            headers={"Origin": origin, "Idempotency-Key": str(uuid4())},
            json={"query": "太空探索", "country": "CN"},
        )
        require(response.status_code == 202 and response.json()["status"] == "queued", "Queue")
        path = "/api/v1/runs/" + response.json()["id"]
        probe(compose, ready=False, queued=1)
        # Demand the first event before unpausing. A buffering proxy cannot pass.
        deadline = time.monotonic() + 45
        with client.stream("GET", path + "/events") as stream:
            stream.raise_for_status()
            for line in stream.iter_lines():
                require(time.monotonic() < deadline, "SSE deadline exceeded")
                if paused and line == "event: progress":
                    compose("unpause", "worker")
                    paused = False
                if line == "event: done":
                    break
            else:
                raise RuntimeError("SSE closed without done")
        require(not paused, "Queued progress missing")
        result = client.get(path).raise_for_status().json()
        require(result["status"] == "completed" and result["results"], "Recovery failed")
        probe(compose, ready=True, queued=0)
        return path, result["results"]
    finally:
        if paused:
            compose("unpause", "worker", check=False)


def exercise(folder):
    env_file, origin, trust = configure(folder)
    project = "pm-drill-" + secrets.token_hex(8)
    base = [*compose_command(env_file), "-p", project]

    def compose(*args, check=True, **kwargs):
        return subprocess.run([*base, *args], check=check, **kwargs)

    try:
        compose("up", "-d", "--build", "--wait", "--wait-timeout", "150")
        with httpx.Client(base_url=origin, verify=trust, trust_env=False, timeout=15) as client:
            register(client, origin)
            check_client_limits(compose, client, origin, folder / "fullchain.pem")
            require(
                client.post(
                    "/api/v1/auth/email-verification/request", headers={"Origin": origin}
                ).status_code
                == 503,
                "Account mail should be disabled",
            )
            probe(compose, ready=True, queued=0)
            print("HTTPS, Host, Origin, secure session and internal probes passed", flush=True)
            path, results = queue_and_recover(client, compose, origin)
            print("Worker expiry, queued SSE, completion and recovery passed", flush=True)
            container = compose("ps", "-q", "db", capture_output=True, text=True).stdout.strip()
            # Seed a non-usable challenge to prove restore does not replay pending codes.
            compose(
                "exec",
                "-T",
                "db",
                "psql",
                "-U",
                "playmatch",
                "-d",
                "playmatch",
                "-v",
                "ON_ERROR_STOP=1",
                "-c",
                "INSERT INTO account_challenges(user_id,purpose,nonce,code_mac,issued_at,guesses_left) "
                "SELECT id, 'verify', 'fixture', '', 0, 0 FROM users",
            )
            target = drill(container)
            print("PostgreSQL restore, heartbeat exclusion and content checks passed", flush=True)
            # Switch only this synthetic deployment. The operator CLI never does this.
            compose("stop", "gateway", "web", "worker", "api")
            with env_file.open("a") as env:
                env.write(f"PLAYMATCH_DB_NAME={target}\n")
            check(env_file, folder / "fullchain.pem", expected_database=target)
            compose("up", "-d", "--wait", "--wait-timeout", "150")
            probe(compose, ready=True, queued=0)
            check_heartbeats(container, target, present=True)
            require(client.get("/api/v1/auth/me").status_code == 200, "Restored session")
            saved = client.get(path).raise_for_status().json()
            require(saved["results"] == results, "Restored results changed")
            replay = client.get(path + "/events").raise_for_status()
            require("event: done" in replay.text.splitlines(), "Restored SSE replay")
            print("Restored database cutover, session, results and SSE replay passed", flush=True)
    finally:
        compose("down", "--volumes", "--rmi", "local")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--disposable", action="store_true", required=True)
    parser.parse_args()
    # Do not inherit operator settings, provider secrets, Compose project or profiles.
    allowed = ("PATH", "HOME", "DOCKER_CONFIG", "LANG", "TMPDIR", "XDG_RUNTIME_DIR")
    environment = {k: os.environ[k] for k in allowed if k in os.environ}
    with (
        patch.dict(os.environ, environment, clear=True),
        tempfile.TemporaryDirectory(prefix="playmatch-") as tmp,
    ):
        exercise(Path(tmp))


if __name__ == "__main__":
    main()

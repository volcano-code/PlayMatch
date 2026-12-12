"""Validate resolved single-host Compose settings and TLS without starting services."""

import argparse
import json
import os
import re
import ssl
import stat
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "services/api"))

from playmatch.config import Settings  # noqa: E402


def compose_command(env_file):
    return [
        "docker",
        "compose",
        "--env-file",
        str(env_file.resolve()),
        "-f",
        str(ROOT / "compose.yaml"),
        "-f",
        str(ROOT / "compose.production.yaml"),
    ]


def check_permissions(path, description):
    if not path.is_file() or stat.S_IMODE(path.stat().st_mode) & 0o077:
        raise ValueError(f"{description} must be a regular file accessible only to its owner")


def check_certificate(host, chain, key, ca_file):
    """Make the system TLS stack verify hostname, trust, dates and key match in memory."""
    server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server.load_cert_chain(chain, key, password=lambda: b"")
    client = ssl.create_default_context(cafile=ca_file)
    client.hostname_checks_common_name = False
    client_in, client_out, server_in, server_out = (ssl.MemoryBIO() for _ in range(4))
    left = client.wrap_bio(client_in, client_out, server_hostname=host)
    right = server.wrap_bio(server_in, server_out, server_side=True)
    for _ in range(16):
        complete = True
        for peer, source, target in ((left, client_out, server_in), (right, server_out, client_in)):
            try:
                peer.do_handshake()
            except ssl.SSLWantReadError:
                complete = False
            target.write(source.read())
        if complete:
            return
    raise ValueError("TLS handshake incomplete")


def validate_stack(stack, ca_file=None, *, expected_database="playmatch"):
    services = stack["services"]
    # The shell can override both the overlay project and --env-file variables.
    if (
        stack["name"] != "playmatch-production"
        or stack["volumes"]["postgres-data"]["name"] != "playmatch-production_postgres-data"
        or not any(
            mount.get("type") == "volume"
            and mount.get("source") == "postgres-data"
            and mount.get("target") == "/var/lib/postgresql/data"
            for mount in services["db"]["volumes"]
        )
    ):
        raise ValueError("Unexpected project or PostgreSQL volume")
    if len(expected_database) > 63 or not re.fullmatch(
        r"playmatch(?:_restore_[a-z0-9][a-z0-9_]*)?", expected_database
    ):
        raise ValueError("Expected the primary or a restored PlayMatch database")
    if any(v.get("ports") for k, v in services.items() if k != "gateway"):
        raise ValueError("Only the HTTPS gateway may publish a port")
    gateway = services["gateway"]
    ports = gateway["ports"]
    if len(ports) != 1 or ports[0]["target"] != 443 or not ports[0].get("host_ip"):
        raise ValueError("Expected one explicitly bound HTTPS gateway")
    authority = gateway["environment"]["PLAYMATCH_PUBLIC_AUTHORITY"]
    password = services["db"]["environment"]["POSTGRES_PASSWORD"]
    api_url = services["api"]["environment"]["DATABASE_URL"]
    proxy = services["api"]["environment"].get("PLAYMATCH_PROXY_SECRET", "")
    if (
        not re.fullmatch(r"[a-zA-Z0-9_-]{32,128}", proxy)
        or "--no-proxy-headers" not in services["api"]["command"]
        or any(
            services[role]["environment"].get("PLAYMATCH_PROXY_SECRET") != proxy
            for role in ("web", "gateway")
        )
    ):
        raise ValueError("Invalid gateway identity")
    for role in ("web", "gateway", "worker", "catalog-sync", "metadata-enrichment", "db"):
        env = services[role]["environment"]
        if any(env.get(key) for key in ("ACCOUNT_CODE_SECRET", "SMTP_PASSWORD")) or (
            role not in ("web", "gateway") and env.get("PLAYMATCH_PROXY_SECRET")
        ):
            raise ValueError("Credentials outside their intended services")
    for name in ("api", "worker", "catalog-sync", "metadata-enrichment"):
        # Validate the same structured settings used by the container. Never print
        # Compose config, Pydantic inputs or connection strings to the operator.
        runtime = services[name]["environment"]
        with patch.dict(os.environ, runtime, clear=True):
            settings = Settings(_env_file=None)
        if (
            settings.playmatch_env != "production"
            or settings.allowed_origins != f"https://{authority}"
            or settings.database_url != api_url
            or api_url != f"postgresql+psycopg://playmatch:{password}@db:5432/{expected_database}"
        ):
            raise ValueError("Production environment mismatch")
    if services["web"]["environment"]["API_INTERNAL_URL"] != "http://api:8000":
        raise ValueError("Unexpected Web upstream")
    public = urlsplit(f"https://{authority}")
    if ports[0].get("published") != str(public.port or 443) or ports[0].get("protocol") != "tcp":
        raise ValueError("The public port must match the direct HTTPS listener")
    mounts = {
        m["target"]: Path(m["source"])
        for m in gateway["volumes"]
        if m.get("type") == "bind" and m.get("read_only")
    }
    chain = mounts["/etc/playmatch/fullchain.pem"]
    key = mounts["/etc/playmatch/privkey.pem"]
    check_permissions(key, "TLS key")
    check_certificate(public.hostname, chain, key, ca_file)
    return {
        "tls_verified": True,
        "published_services": ["gateway"],
        "loopback_only": ports[0]["host_ip"] in {"127.0.0.1", "::1"},
        "checked_runtime_services": 4,
        "database_connection_tested": False,
        "external_reachability_tested": False,
    }


def check(env_file, ca_file=None, *, expected_database="playmatch"):
    check_permissions(env_file, "Environment file")
    resolved = subprocess.run(
        [*compose_command(env_file), "--profile", "*", "config", "--format", "json"],
        capture_output=True,
        check=True,
        timeout=30,
    )
    return validate_stack(json.loads(resolved.stdout), ca_file, expected_database=expected_database)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", type=Path, required=True)
    parser.add_argument("--ca-file", type=Path, help="Optional private CA trust bundle")
    parser.add_argument(
        "--expected-database", default="playmatch", help="Confirm a restored target independently"
    )
    args = parser.parse_args()
    try:
        result = check(args.env_file, args.ca_file, expected_database=args.expected_database)
    except subprocess.SubprocessError:
        print(
            "Cannot resolve Compose. Check the plugin, required variables and paths.",
            file=sys.stderr,
        )
    except ssl.SSLError:
        print("TLS verification failed. Check SAN, dates, chain, trust and key.", file=sys.stderr)
    except (OSError, ValueError, TypeError, KeyError):
        print(
            "Check permissions, HTTPS authority, project, volume, expected database and credentials.",
            file=sys.stderr,
        )
    else:
        print(json.dumps(result))
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())

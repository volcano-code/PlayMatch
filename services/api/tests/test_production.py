"""Offline checks for resolved Compose settings. No Docker daemon or network required."""

import json
import os
import shutil
import ssl
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock, patch

import pytest
from playmatch.config import Settings
from pydantic import ValidationError

ROOT = Path(__file__).resolve().parents[3]
with patch.object(sys, "path", [str(ROOT), *sys.path]):
    from scripts import check_production as preflight

PASSWORD = "test-only-credential_".ljust(32, "x")
PROXY = "gateway-fixture_".ljust(32, "x")
AUTHORITY = "play.example.test:8443"
RUNTIME = {
    "PLAYMATCH_ENV": "production",
    "COOKIE_SECURE": "true",
    "RUN_EXECUTION_MODE": "external",
    "ALLOWED_ORIGINS": "https://" + AUTHORITY,
    "DATABASE_URL": f"postgresql+psycopg://playmatch:{PASSWORD}@db:5432/playmatch",
}
WORKERS = ("worker", "catalog-sync", "metadata-enrichment")


def settings_from(values):
    with patch.dict(os.environ, values, clear=True):
        return Settings(_env_file=None)


def test_local_settings_keep_quickstart_defaults():
    local = settings_from({})
    assert local.playmatch_env == "local" and not local.cookie_secure
    assert local.run_execution_mode == "embedded"
    assert local.database_url.startswith("sqlite:")
    assert local.origins == {"http://localhost:3000", "http://127.0.0.1:3000"}


def test_production_accepts_one_https_origin_and_private_postgres_configuration():
    config = settings_from(RUNTIME)
    assert config.cookie_secure and config.run_execution_mode == "external"
    assert config.origins == {"https://" + AUTHORITY}
    assert PASSWORD not in str(config) + repr(config)
    plain = settings_from(
        {
            **RUNTIME,
            "ALLOWED_ORIGINS": "https://my-app.example.test",
            "DATABASE_URL": RUNTIME["DATABASE_URL"].replace("+psycopg", ""),
        }
    )
    assert plain.origins == {"https://my-app.example.test"}
    ip = settings_from({**RUNTIME, "ALLOWED_ORIGINS": "https://127.0.0.1:8443"})
    assert ip.origins == {"https://127.0.0.1:8443"}


@pytest.mark.parametrize(
    "origin",
    [
        "",
        "http://play.example.test",
        "https://PLAY.example.test",
        "https://play.example.test/",
        "https://play.example.test/path",
        "https://user@play.example.test",
        "https://play.example.test?x",
        "https://play.example.test#x",
        "https://example.test,https://other.test",
        "https://bad..test",
        "https://-bad.test",
        "https://example.test:443",
        "https://example.test:0",
        "https://example.test:65536",
        "https://example.test:08443",
        "https://127.1",
        "https://0x7f000001",
        "https://256.257.258.259",
        "https://example.123",
    ],
)
def test_production_rejects_noncanonical_browser_origins(origin):
    with pytest.raises(ValidationError):
        settings_from({**RUNTIME, "ALLOWED_ORIGINS": origin})


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("COOKIE_SECURE", "false"),
        ("RUN_EXECUTION_MODE", "embedded"),
        ("DATABASE_URL", "sqlite:///local.sqlite"),
        ("DATABASE_URL", RUNTIME["DATABASE_URL"].replace(PASSWORD, PASSWORD[:-1])),
        ("DATABASE_URL", RUNTIME["DATABASE_URL"].replace(PASSWORD, PASSWORD + "@")),
        ("DATABASE_URL", RUNTIME["DATABASE_URL"].replace("db:5432", "db:0")),
        ("DATABASE_URL", RUNTIME["DATABASE_URL"].replace("db:5432", "db:65536")),
        ("DATABASE_URL", RUNTIME["DATABASE_URL"].replace("db:5432", "..")),
    ],
)
def test_production_settings_fail_closed_without_echoing_inputs(name, value):
    with pytest.raises(ValidationError) as error:
        settings_from({**RUNTIME, name: value})
    assert PASSWORD[:-1] not in str(error.value) + repr(error.value)


@pytest.fixture
def stack(tmp_path):
    volumes = []
    for filename in ("privkey.pem", "fullchain.pem"):
        path = tmp_path / filename
        path.write_text("fixture")
        path.chmod(0o600)
        volumes.append(
            {
                "type": "bind",
                "source": str(path),
                "target": "/etc/playmatch/" + filename,
                "read_only": True,
            }
        )
    return {
        "name": "playmatch-production",
        "volumes": {"postgres-data": {"name": "playmatch-production_postgres-data"}},
        "services": {
            **{name: {"environment": RUNTIME.copy()} for name in WORKERS},
            "api": {
                "environment": {**RUNTIME, "PLAYMATCH_PROXY_SECRET": PROXY},
                "command": ["uvicorn", "--no-proxy-headers"],
            },
            "db": {
                "environment": {"POSTGRES_PASSWORD": PASSWORD, "POSTGRES_DB": "playmatch"},
                "volumes": [
                    {
                        "type": "volume",
                        "source": "postgres-data",
                        "target": "/var/lib/postgresql/data",
                    }
                ],
            },
            "web": {
                "environment": {
                    "API_INTERNAL_URL": "http://api:8000",
                    "PLAYMATCH_PROXY_SECRET": PROXY,
                }
            },
            "gateway": {
                "ports": [
                    {"host_ip": "127.0.0.1", "target": 443, "published": "8443", "protocol": "tcp"}
                ],
                "environment": {
                    "PLAYMATCH_PUBLIC_AUTHORITY": AUTHORITY,
                    "PLAYMATCH_PROXY_SECRET": PROXY,
                },
                "volumes": volumes,
            },
        },
    }


@pytest.fixture
def cli(stack, tmp_path, monkeypatch):
    env = tmp_path / "production.env"
    env.write_text("POSTGRES_PASSWORD=" + PASSWORD)
    env.chmod(0o600)
    ca = tmp_path / "test-ca.pem"
    monkeypatch.setattr(
        sys, "argv", ["check_production", "--env-file", str(env), "--ca-file", str(ca)]
    )
    resolve = Mock(
        side_effect=lambda *a, **kw: subprocess.CompletedProcess(a, 0, json.dumps(stack).encode())
    )
    verify = Mock()
    monkeypatch.setattr(preflight.subprocess, "run", resolve)
    monkeypatch.setattr(preflight, "check_certificate", verify)
    return env, ca, resolve, verify


def test_preflight_checks_all_profiles_and_only_reports_verified_facts(
    stack, cli, tmp_path, monkeypatch, capsys
):
    env, ca, resolve, verify = cli
    monkeypatch.setenv("PLAYMATCH_ENV", "local")
    for name in ("api", *WORKERS):
        stack["services"][name]["environment"]["DATABASE_URL"] += "_restore_20261212"
    monkeypatch.setattr(
        sys, "argv", [*sys.argv, "--expected-database", "playmatch_restore_20261212"]
    )
    assert preflight.main() == 0
    assert os.environ["PLAYMATCH_ENV"] == "local"
    resolve.assert_called_once_with(
        [
            "docker",
            "compose",
            "--env-file",
            str(env),
            "-f",
            str(ROOT / "compose.yaml"),
            "-f",
            str(ROOT / "compose.production.yaml"),
            "--profile",
            "*",
            "config",
            "--format",
            "json",
        ],
        capture_output=True,
        check=True,
        timeout=30,
    )
    verify.assert_called_once_with(
        "play.example.test", tmp_path / "fullchain.pem", tmp_path / "privkey.pem", ca
    )
    out, err = capsys.readouterr()
    assert not err and PASSWORD not in out
    assert json.loads(out) == {
        "tls_verified": True,
        "published_services": ["gateway"],
        "loopback_only": True,
        "checked_runtime_services": 4,
        "database_connection_tested": False,
        "external_reachability_tested": False,
    }


@pytest.mark.parametrize(
    ("service", "key", "value"),
    [
        ("api", "COOKIE_SECURE", "false"),
        ("api", "PLAYMATCH_PROXY_SECRET", ""),
        ("web", "PLAYMATCH_PROXY_SECRET", PROXY + "x"),
        ("gateway", "PLAYMATCH_PROXY_SECRET", PASSWORD),
        ("api", "ACCOUNT_EMAIL_ENABLED", "true"),
        ("worker", "SMTP_PASSWORD", PASSWORD),
        ("gateway", "ACCOUNT_CODE_SECRET", PROXY),
        ("catalog-sync", "PLAYMATCH_PROXY_SECRET", PROXY),
        ("worker", "RUN_EXECUTION_MODE", "embedded"),
        ("catalog-sync", "PLAYMATCH_ENV", "local"),
        ("metadata-enrichment", "DATABASE_URL", RUNTIME["DATABASE_URL"] + "_different"),
        ("gateway", "PLAYMATCH_PUBLIC_AUTHORITY", "other.example.test"),
        ("db", "POSTGRES_PASSWORD", PASSWORD + "_different"),
        ("web", "API_INTERNAL_URL", "http://other:8000"),
    ],
)
def test_preflight_detects_mismatched_services_before_tls(stack, cli, capsys, service, key, value):
    _, _, _, verify = cli
    stack["services"][service]["environment"][key] = value
    assert preflight.main() == 2
    verify.assert_not_called()
    out, err = capsys.readouterr()
    assert not out and err
    assert PASSWORD not in err and "postgresql" not in err


@pytest.mark.parametrize(
    "case",
    [
        "web",
        "duplicate",
        "wrong_target",
        "implicit_bind",
        "wrong_port",
        "key_write",
        "chain_volume",
    ],
)
def test_preflight_rejects_port_and_mount_drift(stack, cli, case):
    _, _, _, verify = cli
    services = stack["services"]
    gateway = services["gateway"]
    if case == "web":
        services["web"]["ports"] = [{"target": 3000}]
    elif case == "duplicate":
        gateway["ports"].append({"target": 80})
    elif case == "wrong_target":
        gateway["ports"][0]["target"] = 80
    elif case == "wrong_port":
        gateway["ports"][0]["published"] = "443"
    elif case == "implicit_bind":
        del gateway["ports"][0]["host_ip"]
    elif case == "key_write":
        gateway["volumes"][0]["read_only"] = False
    else:
        gateway["volumes"][1]["type"] = "volume"
    assert preflight.main() == 2
    verify.assert_not_called()


@pytest.mark.parametrize(
    "case", ["env_readable", "key_readable", "missing_key", "short_password", "compose", "tls"]
)
def test_preflight_fails_without_disclosing_credentials(stack, cli, capsys, tmp_path, case):
    env, _, resolve, verify = cli
    key = tmp_path / "privkey.pem"
    if case == "env_readable":
        env.chmod(0o640)
    elif case == "key_readable":
        key.chmod(0o604)
    elif case == "missing_key":
        key.unlink()
    elif case == "short_password":
        stack["services"]["db"]["environment"]["POSTGRES_PASSWORD"] = PASSWORD[:-1]
        for name in ("api", *WORKERS):
            runtime = stack["services"][name]["environment"]
            runtime["DATABASE_URL"] = runtime["DATABASE_URL"].replace(PASSWORD, PASSWORD[:-1])
    elif case == "compose":
        resolve.side_effect = subprocess.CalledProcessError(1, [PASSWORD], stderr=PASSWORD)
    else:
        verify.side_effect = ssl.SSLError(PASSWORD)
    assert preflight.main() == 2
    assert resolve.call_count == int(case != "env_readable")
    assert verify.call_count == int(case == "tls")
    out, err = capsys.readouterr()
    assert not out and err
    assert PASSWORD[:-1] not in err and "postgresql" not in err


@pytest.mark.skipif(
    not shutil.which("openssl"), reason="openssl is required for ephemeral test keys"
)
def test_certificate_verifies_san_trust_and_key_without_binding_a_port(tmp_path):
    chain, key = tmp_path / "fullchain.pem", tmp_path / "privkey.pem"
    other, other_key = tmp_path / "other.pem", tmp_path / "other-key.pem"
    for cert, private in ((chain, key), (other, other_key)):
        subprocess.run(
            [
                "openssl",
                "req",
                "-x509",
                "-newkey",
                "ec",
                "-pkeyopt",
                "ec_paramgen_curve:P-256",
                "-nodes",
                "-days",
                "1",
                "-subj",
                "/CN=other.example.test",
                "-addext",
                "subjectAltName=DNS:play.example.test",
                "-out",
                str(cert),
                "-keyout",
                str(private),
            ],
            check=True,
            capture_output=True,
            timeout=10,
        )
    preflight.check_certificate("play.example.test", chain, key, chain)
    with pytest.raises(ssl.SSLCertVerificationError):
        preflight.check_certificate("other.example.test", chain, key, chain)
    with pytest.raises(ssl.SSLCertVerificationError):
        preflight.check_certificate("play.example.test", chain, key, other)
    with pytest.raises(ssl.SSLError):
        preflight.check_certificate("play.example.test", chain, other_key, chain)


@pytest.mark.parametrize(
    "case",
    [
        "project",
        "volume",
        "bind",
        "drift",
        "postgres",
        "template1",
        "playmatch_restore_",
        "playmatch_restore_" + "x" * 47,
    ],
)
def test_project_and_restore_target_must_be_confirmed(stack, cli, monkeypatch, case):
    _, _, _, verify = cli
    if case == "project":
        stack["name"] = "playmatch"
    elif case == "volume":
        stack["volumes"]["postgres-data"]["name"] = "playmatch_postgres-data"
    elif case == "bind":
        stack["services"]["db"]["volumes"][0]["type"] = "bind"
    else:
        name = "playmatch_restore_other" if case == "drift" else case
        if case != "drift":
            monkeypatch.setattr(sys, "argv", [*sys.argv, "--expected-database", name])
        for role in ("api", *WORKERS):
            env = stack["services"][role]["environment"]
            env["DATABASE_URL"] = env["DATABASE_URL"].rsplit("/", 1)[0] + "/" + name
    assert preflight.main() == 2
    verify.assert_not_called()

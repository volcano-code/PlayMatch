"""No external providers. Real SMTP exercises use only a loopback listener and a temporary CA."""

import re
import secrets
import smtplib
import socket
import ssl
import subprocess
from concurrent.futures import ThreadPoolExecutor
from email import policy
from email.parser import BytesParser
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient
from playmatch.account_mail import AccountMailError, send_account_code, valid_mailbox
from playmatch.config import Settings
from playmatch.main import create_app
from pydantic import SecretStr

RECIPIENT = "reader.one+test@example.test"
SENDER = "account@example.test"
CODE = "00123456"


@pytest.fixture
def mail_config():
    return SimpleNamespace(
        account_email_enabled=True,
        smtp_host="127.0.0.1",
        smtp_port=465,
        smtp_from=SENDER,
        smtp_username="synthetic-user",
        smtp_password=SecretStr(secrets.token_urlsafe(16)),
        smtp_security="ssl",
    )


@pytest.mark.parametrize(
    "address",
    [
        RECIPIENT,
        "A_B+c-1@Sender.Example.test",
        "reader@xn--fsqu00a.example",
        ("x" * 64) + "@example.test",
        "x@" + "a" * 63 + "." + "b" * 63 + "." + "c" * 63 + "." + "d" * 60,
    ],
)
def test_single_address(address):
    assert valid_mailbox(address)


@pytest.mark.parametrize(
    "address",
    [
        None,
        "",
        "missing-at",
        "x@example",
        "x@example.123",
        "x@-bad.test",
        "x@bad-.test",
        "x@bad..test",
        "x@bad.org.",
        "x@example.test\n",
        " x@example.test",
        "x@bad_domain.test",
        "x@例子.test",
        "K@example.test",
        "x@a.test@y.test",
        "x..y@example.test",
        "x.@example.test",
        ".x@example.test",
        "Hidden <hidden@example.test>",
        "x@example.test,y@example.test",
        "x@example.test;other@example.test",
        "x@example.test\r\nBCC:y@example.test",
        "x\x00y@example.test",
        "x(y)@example.test",
        '"x"@example.test',
        "x" * 65 + "@example.test",
        "x@" + "y" * 64 + ".test",
        "x@" + "a" * 63 + "." + "b" * 63 + "." + "c" * 63 + "." + "d" * 61,
    ],
)
def test_not_a_single_safe_mailbox(address):
    assert not valid_mailbox(address)


@pytest.fixture
def fake_smtp(monkeypatch):
    smtp = MagicMock()
    smtp.return_value.send_message.return_value = {}
    monkeypatch.setattr(smtplib, "SMTP_SSL", smtp)
    monkeypatch.setattr(smtplib, "SMTP", smtp)
    return smtp


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("recipient", "x@example.test,y@example.test"),
        ("purpose", "unknown"),
        ("code", "1" * 7),
        ("code", "1" * 9),
        ("code", "１２３４５６７８"),
        ("code", CODE + "\n"),
        ("smtp_from", "x@example.test\r\nBcc:y@example.test"),
        ("account_email_enabled", False),
        ("smtp_security", "plaintext"),
        ("smtp_host", ""),
        ("smtp_port", 0),
        ("smtp_username", ""),
        ("smtp_password", SecretStr("")),
    ],
)
def test_invalid_input_never_opens_connection(mail_config, fake_smtp, name, value):
    params = {"recipient": RECIPIENT, "purpose": "verify", "code": CODE}
    if name in params:
        params[name] = value
    else:
        setattr(mail_config, name, value)
    with pytest.raises(AccountMailError):
        send_account_code(mail_config, **params)
    fake_smtp.assert_not_called()


@pytest.mark.parametrize("step", ["connect", "upgrade", "login", "send", "refused", "disconnect"])
def test_private_failures_are_sanitized(mail_config, fake_smtp, step, caplog, capsys):
    mail_config.smtp_security = "starttls"
    private = f"{RECIPIENT} {CODE} {mail_config.smtp_password.get_secret_value()}"
    client = fake_smtp.return_value
    if step == "connect":
        fake_smtp.side_effect = TimeoutError(private)
    elif step == "upgrade":
        client.starttls.side_effect = smtplib.SMTPNotSupportedError(private)
    elif step == "login":
        client.login.side_effect = smtplib.SMTPAuthenticationError(535, private.encode())
    elif step == "send":
        client.send_message.side_effect = smtplib.SMTPDataError(550, private.encode())
    elif step == "refused":
        client.send_message.return_value = {RECIPIENT: (550, private.encode())}
    else:
        client.send_message.side_effect = smtplib.SMTPServerDisconnected(private)
    with pytest.raises(AccountMailError) as raised:
        send_account_code(mail_config, RECIPIENT, "reset", CODE)
    assert str(raised.value) == "account_mail_unavailable"
    assert raised.value.__context__ is None
    assert not caplog.records
    assert capsys.readouterr() == ("", "")
    assert fake_smtp.call_count == 1
    if step in {"connect", "upgrade"}:
        client.login.assert_not_called()
    if step in {"connect", "upgrade", "login"}:
        client.send_message.assert_not_called()


def _loopback_tls(tmp_path, san):
    cert, key = tmp_path / "server.pem", tmp_path / "key.pem"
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
            "/CN=127.0.0.1",
            "-addext",
            "subjectAltName=" + san,
            "-keyout",
            str(key),
            "-out",
            str(cert),
        ],
        capture_output=True,
        check=True,
    )
    server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server.load_cert_chain(cert, key)
    return server, cert


def _receive(listener, context, starttls):
    """One-message loopback sink. Never store AUTH contents or write the message to disk."""
    connection, _ = listener.accept()
    with connection:
        connection.settimeout(4)
        if starttls:
            with connection.makefile("rb") as stream:
                connection.sendall(b"220 test\r\n")
                assert stream.readline().lower().startswith(b"ehlo ")
                connection.sendall(b"250-test\r\n250-AUTH PLAIN\r\n250 STARTTLS\r\n")
                assert stream.readline().upper() == b"STARTTLS\r\n"
                connection.sendall(b"220 upgrade\r\n")
        try:
            tls = context.wrap_socket(connection, server_side=True)
        except ssl.SSLError:
            return None
        with tls, tls.makefile("rb") as stream:
            if not starttls:
                tls.sendall(b"220 test\r\n")
            assert stream.readline().lower().startswith(b"ehlo ")
            tls.sendall(b"250-test\r\n250 AUTH PLAIN\r\n")
            did_auth = stream.readline().upper().startswith(b"AUTH PLAIN ")
            assert did_auth
            tls.sendall(b"235 accepted\r\n")
            assert stream.readline().lower() == f"mail from:<{SENDER}>\r\n".encode()
            tls.sendall(b"250 sender\r\n")
            assert stream.readline().lower() == f"rcpt to:<{RECIPIENT}>\r\n".encode()
            tls.sendall(b"250 recipient\r\n")
            assert stream.readline().lower() == b"data\r\n"
            tls.sendall(b"354 send\r\n")
            payload = []
            while line := stream.readline():
                if line == b".\r\n":
                    break
                payload.append(line)
            tls.sendall(b"250 received\r\n")
            assert stream.readline().upper() == b"QUIT\r\n"
            tls.sendall(b"221 bye\r\n")
            return BytesParser(policy=policy.default).parsebytes(b"".join(payload))


@pytest.mark.parametrize("mode", ["starttls", "ssl"])
@pytest.mark.parametrize("trust", ["good", "untrusted", "wrong_san"])
def test_loopback_smtp_tls(mail_config, mode, trust, tmp_path, monkeypatch):
    san = "DNS:localhost" if trust == "wrong_san" else "IP:127.0.0.1"
    context, cert = _loopback_tls(tmp_path, san)
    if trust != "untrusted":
        monkeypatch.setenv("SSL_CERT_FILE", str(cert))
    tls_log = tmp_path / "no-session-secrets.log"
    monkeypatch.setenv("SSLKEYLOGFILE", str(tls_log))
    monkeypatch.setattr(socket, "getfqdn", lambda: "client.example.test")
    mail_config.smtp_security = mode
    purpose, intent = ("verify", "验证邮箱") if mode == "ssl" else ("reset", "重置密码")
    with socket.socket() as listener, ThreadPoolExecutor(max_workers=1) as pool:
        listener.settimeout(4)
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        mail_config.smtp_port = listener.getsockname()[1]
        task = pool.submit(_receive, listener, context, mode == "starttls")
        if trust != "good":
            with pytest.raises(AccountMailError):
                send_account_code(mail_config, RECIPIENT, purpose, CODE)
            assert task.result(timeout=5) is None
            return
        try:
            send_account_code(mail_config, RECIPIENT, purpose, CODE)
        finally:
            message = task.result(timeout=5)
    if tls_log.exists():
        assert all(line.startswith("#") for line in tls_log.read_text().splitlines())
    assert message["From"] == SENDER and message["To"] == RECIPIENT
    assert not message["Bcc"] and not message["Cc"]
    assert intent in message["Subject"] and CODE not in message["Subject"]
    assert message.get_content_type() == "text/plain"
    body = message.get_content()
    assert intent in body and body.count(CODE) == 1 and "10 分钟" in body
    assert "://" not in body and mail_config.smtp_password.get_secret_value() not in body


def test_real_application_verifies_and_recovers_via_loopback_smtp(
    tmp_path, monkeypatch, mail_config, catalog
):
    """Keep the real adapter for both HTTP flows. No test route or mock sender."""
    context, cert = _loopback_tls(tmp_path, "IP:127.0.0.1")
    monkeypatch.setenv("SSL_CERT_FILE", str(cert))
    monkeypatch.setattr(socket, "getfqdn", lambda: "client.example.test")
    auth = "/api/v1/auth/"
    with socket.socket() as listener, ThreadPoolExecutor(max_workers=1) as pool:
        listener.settimeout(6)
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        mail_config.smtp_port = listener.getsockname()[1]
        config = Settings(
            _env_file=None,
            **vars(mail_config),
            database_url=f"sqlite:///{tmp_path / 'local.sqlite'}",
            run_execution_mode="external",
            account_code_secret=secrets.token_hex(32),
        )
        with TestClient(create_app(config, catalog=catalog)) as client:
            user = {"email": RECIPIENT, "password": secrets.token_hex(16)}
            assert client.post(auth + "register", json=user).status_code == 201
            for operation in ("email-verification", "password-reset"):
                verifying = operation == "email-verification"
                if not verifying:
                    assert client.post(auth + "logout").status_code == 204
                request = {} if verifying else {"email": RECIPIENT}
                task = pool.submit(_receive, listener, context, False)
                sent = client.post(auth + operation + "/request", json=request)
                assert sent.status_code == 202
                message = task.result(timeout=7)
                codes = re.findall(r"\b[0-9]{8}\b", message.get_content())
                assert len(codes) == 1 and codes[0] not in sent.text
                payload = {**request, "code": codes[0]}
                if not verifying:
                    user["password"] = secrets.token_hex(16)
                    payload["new_password"] = user["password"]
                result = client.post(auth + operation + "/confirm", json=payload)
                assert result.status_code == (200 if verifying else 204)
            assert client.get(auth + "me").status_code == 401
            assert client.post(auth + "login", json=user).json()["email_verified"]

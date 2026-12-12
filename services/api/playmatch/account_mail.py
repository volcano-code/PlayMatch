"""One-recipient transactional mail. No links, tracking, retries or cleartext transport."""

import re
import smtplib
import ssl
from email.message import EmailMessage
from email.policy import SMTP
from email.utils import formatdate, make_msgid
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from playmatch.config import Settings


class AccountMailError(Exception):
    """The only delivery error exposed to callers. SMTP replies can contain private data."""


def valid_mailbox(value: str) -> bool:
    """Accept a single bare ASCII address with an unambiguous SMTP envelope."""
    if not isinstance(value, str) or not value.isascii() or len(value) > 254:
        return False
    local, _, domain = value.partition("@")
    if len(local) > 64 or not re.fullmatch(r"[a-zA-Z0-9_+-]+(?:\.[a-zA-Z0-9_+-]+)*", local):
        return False
    labels = domain.split(".")
    return (
        len(labels) >= 2
        and not labels[-1].isdigit()
        and all(
            re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?", label)
            for label in labels
        )
    )


def _message(sender: str, recipient: str, purpose: str, code: str) -> EmailMessage:
    if (
        not valid_mailbox(sender)
        or not valid_mailbox(recipient)
        or not re.fullmatch("[0-9]{8}", code)
    ):
        raise AccountMailError
    action = {"verify": "验证邮箱", "reset": "重置密码"}[purpose]
    message = EmailMessage(policy=SMTP)
    message["From"] = sender
    message["To"] = recipient
    message["Subject"] = f"PlayMatch · {action}"
    message["Date"] = formatdate()
    message["Message-ID"] = make_msgid(domain=sender.partition("@")[2])
    message.set_content(
        f"你正在为 PlayMatch 账户{action}。\n\n验证码为 {code}，10 分钟内有效，仅限本次{action}使用。\n\n"
        "请勿向任何人透露验证码。如果你没有发起此操作，请忽略这封邮件。",
        charset="utf-8",
        cte="base64",
    )
    return message


def send_account_code(
    settings: "Settings", recipient: str, purpose: Literal["verify", "reset"], code: str
) -> None:
    """Submit one code over authenticated TLS. Acceptance does not prove inbox delivery."""
    try:
        if not settings.account_email_enabled:
            raise AccountMailError
        message = _message(settings.smtp_from, recipient, purpose, code)
        host = settings.smtp_host
        port = settings.smtp_port
        username = settings.smtp_username
        password = settings.smtp_password.get_secret_value()
        if not host or not 1 <= port <= 65535 or not username or not password:
            raise AccountMailError
        security = settings.smtp_security
        context = ssl.create_default_context()
        context.hostname_checks_common_name = False
        if getattr(context, "keylog_filename", None):
            context.keylog_filename = None  # Ignore an inherited SSLKEYLOGFILE for account mail.
        if security == "ssl":
            smtp = smtplib.SMTP_SSL(host, port, timeout=8, context=context)
        elif security == "starttls":
            smtp = smtplib.SMTP(host, port, timeout=8)
        else:
            raise AccountMailError
        with smtp:
            if security == "starttls":
                smtp.starttls(context=context)
            smtp.login(username, password)
            if smtp.send_message(message, from_addr=settings.smtp_from, to_addrs=[recipient]):
                raise AccountMailError
        return
    except Exception:
        # Drop the original exception *and* its context, including provider replies.
        pass
    raise AccountMailError("account_mail_unavailable")

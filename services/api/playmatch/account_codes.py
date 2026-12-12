"""Issue and consume purpose-bound email codes, serializing writes per account."""

import hmac
import logging
import secrets
import time
from typing import Literal

from sqlalchemy import delete, select, update
from sqlalchemy.exc import SQLAlchemyError

from playmatch.account_mail import AccountMailError
from playmatch.models import AccountChallenge, SessionRecord, UserRecord
from playmatch.run_queue import database_now
from playmatch.security import password_hasher

logger = logging.getLogger(__name__)
Purpose = Literal["verify", "reset"]
LIFETIME = 600
COOLDOWN = 60
GUESSES = 5


def code_mac(settings, row: AccountChallenge, code: str) -> str:
    secret = settings.account_code_secret.get_secret_value().encode()
    payload = f"{row.user_id}:{row.purpose}:{row.nonce}:{code}".encode()
    return hmac.digest(secret, payload, "sha256").hex()


def lock_account(session, email):
    # Take the same write lock for issuance, guesses and consumption, including
    # on SQLite where SELECT FOR UPDATE is a no-op. Read only after locking.
    result = session.execute(
        update(UserRecord)
        .where(UserRecord.email == email)
        .values(email_verified=UserRecord.email_verified)
    )
    if not result.rowcount:
        return None
    return session.scalar(select(UserRecord).where(UserRecord.email == email))


def live_session(session, user_id, session_hash):
    return (
        session.scalar(
            select(SessionRecord.user_id).where(
                SessionRecord.token_hash == session_hash,
                SessionRecord.user_id == user_id,
                SessionRecord.expires_at > time.time(),
            )
        )
        is not None
    )


def issue(state, email: str, purpose: Purpose, session_hash: str | None):
    with state.database.sessions.begin() as session:
        user = lock_account(session, email)
        if not user:
            return None
        if purpose == "verify" and (
            user.email_verified or not live_session(session, user.id, session_hash)
        ):
            return None
        now = database_now(session)
        row = session.get(AccountChallenge, (user.id, purpose))
        if row is None:
            row = AccountChallenge(user_id=user.id, purpose=purpose)
            session.add(row)
        elif now - row.issued_at < COOLDOWN:
            return None
        code = f"{secrets.randbelow(10**8):08d}"
        row.nonce = secrets.token_hex(16)
        row.issued_at = now
        row.guesses_left = GUESSES
        row.code_mac = code_mac(state.settings, row, code)
        return user.id, row.nonce, code


def deliver(state, email: str, purpose: Purpose, session_hash: str | None = None):
    """Run after the generic response, including lookup for unknown accounts."""
    try:
        pending = issue(state, email, purpose, session_hash)
        if not pending:
            return
        user_id, nonce, code = pending
        # Never hold a database transaction while connecting to a mail server.
        try:
            state.account_sender(state.settings, email, purpose, code)
        except AccountMailError:
            logger.warning("account_mail_delivery_failed")
            with state.database.sessions.begin() as session:
                # A delayed transport failure must not invalidate a newer issue.
                session.execute(
                    update(AccountChallenge)
                    .where(
                        AccountChallenge.user_id == user_id,
                        AccountChallenge.purpose == purpose,
                        AccountChallenge.nonce == nonce,
                    )
                    .values(guesses_left=0, code_mac="")
                )
    except SQLAlchemyError:
        logger.warning("account_mail_storage_failed")


def confirm(
    state, email: str, purpose: Purpose, code: str, *, session_hash=None, new_password=None
) -> bool:
    """Commit failed guesses as well as successful consumption, in one transaction."""
    with state.database.sessions.begin() as session:
        user = lock_account(session, email)
        if not user:
            return False
        if purpose == "verify" and not live_session(session, user.id, session_hash):
            return False
        row = session.get(AccountChallenge, (user.id, purpose))
        if not row or not row.guesses_left:
            return False
        age = database_now(session) - row.issued_at
        if not 0 <= age < LIFETIME:
            session.delete(row)
            return False
        if not hmac.compare_digest(code_mac(state.settings, row, code), row.code_mac):
            row.guesses_left -= 1
            if not row.guesses_left:
                row.code_mac = ""
            return False
        if purpose == "verify":
            user.email_verified = True
            session.delete(row)
        else:
            user.password_hash = password_hasher.hash(new_password)
            session.execute(delete(SessionRecord).where(SessionRecord.user_id == user.id))
            session.execute(delete(AccountChallenge).where(AccountChallenge.user_id == user.id))
        return True

import hashlib
import hmac
import os
import secrets
import time

from sqlalchemy import delete, select

from . import db

_N = 2 ** 14


def hash_password(password: str) -> str:
    salt = os.urandom(16)
    key = hashlib.scrypt(password.encode(), salt=salt, n=_N, r=8, p=1)
    return f"{salt.hex()}${key.hex()}"


def verify_password(password: str, stored: str | None) -> bool:
    if not stored:
        return False
    salt, key = stored.split("$")
    test = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=_N, r=8, p=1)
    return hmac.compare_digest(test.hex(), key)


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def issue_token(user_id: int, ttl_seconds: int = 7 * 86400) -> str:
    """Only the SHA-256 of the token is stored."""
    token = "tg_" + secrets.token_urlsafe(32)
    with db.engine.begin() as c:
        c.execute(db.tokens.insert().values(token_hash=_digest(token), user_id=user_id,
                                            expires_at=time.time() + ttl_seconds))
    return token


def user_for_token(token: str) -> dict | None:
    if not token:
        return None
    q = (select(db.users).join(db.tokens)
         .where(db.tokens.c.token_hash == _digest(token), db.tokens.c.expires_at > time.time()))
    with db.engine.connect() as c:
        row = c.execute(q).mappings().first()
    return dict(row) if row else None


def revoke_token(token: str) -> None:
    with db.engine.begin() as c:
        c.execute(delete(db.tokens).where(db.tokens.c.token_hash == _digest(token)))

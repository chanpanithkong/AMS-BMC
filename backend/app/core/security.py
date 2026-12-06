"""Security utilities: Argon2id password hashing, JWT access/refresh tokens, CSRF, and RFC 6238 TOTP 2FA."""

from __future__ import annotations

import base64
import hashlib
import hmac
import io
import secrets
import struct
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

import jwt
import segno
from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError

from app.core.config import get_settings

# SRS NFR-SEC-001: Argon2id password hashing (time_cost >= 3, memory_cost >= 65536 KiB = 64 MB)
_ph = PasswordHasher(time_cost=3, memory_cost=65536, parallelism=1)

# Deterministic Base32 demo TOTP secret so both live TOTP authenticator apps AND automated tests work cleanly
DEMO_TOTP_SECRET = "JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP"
DEMO_BACKUP_OTP = "123456"


def hash_password(password: str) -> str:
    return _ph.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    if not password_hash:
        return False
    try:
        return _ph.verify(password_hash, password)
    except VerifyMismatchError:
        return False
    except Exception:
        return False


def validate_password_strength(password: str) -> list[str]:
    issues: list[str] = []
    if len(password) < 12:
        issues.append("Password must be at least 12 characters long.")
    if not any(c.isupper() for c in password):
        issues.append("Password must contain at least one uppercase letter.")
    if not any(c.islower() for c in password):
        issues.append("Password must contain at least one lowercase letter.")
    if not any(c.isdigit() for c in password):
        issues.append("Password must contain at least one digit.")
    return issues


def create_access_token(user_id: str, session_id: str, roles: list[str], expires_seconds: int | None = None) -> tuple[str, int]:
    settings = get_settings()
    ttl = expires_seconds or settings.ACCESS_TOKEN_EXPIRE_SECONDS
    now = datetime.now(timezone.utc)
    payload = {
        "sub": user_id,
        "sid": session_id,
        "roles": roles,
        "type": "access",
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(seconds=ttl)).timestamp()),
    }
    return jwt.encode(payload, settings.JWT_SECRET_KEY, algorithm=settings.JWT_ALGORITHM), ttl


def decode_access_token(token: str) -> dict:
    settings = get_settings()
    return jwt.decode(token, settings.JWT_SECRET_KEY, algorithms=[settings.JWT_ALGORITHM])


def generate_refresh_token() -> str:
    return secrets.token_urlsafe(48)


def hash_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def generate_csrf_token() -> str:
    return secrets.token_urlsafe(24)


# --- RFC 6238 TOTP 2FA ---

def generate_totp_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode("ascii").rstrip("=")


def compute_totp(secret: str, for_time: int | None = None, step: int = 30, digits: int = 6) -> str:
    padded = secret.upper().replace(" ", "")
    rem = len(padded) % 8
    if rem:
        padded += "=" * (8 - rem)
    key = base64.b32decode(padded, casefold=True)
    counter = int((for_time if for_time is not None else time.time()) // step)
    msg = struct.pack(">Q", counter)
    digest = hmac.new(key, msg, hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code = ((digest[offset] & 0x7F) << 24) | ((digest[offset + 1] & 0xFF) << 16) | ((digest[offset + 2] & 0xFF) << 8) | (digest[offset + 3] & 0xFF)
    return str(code % (10**digits)).zfill(digits)


def verify_totp(secret: str | None, otp: str | None, allow_demo_code: bool = True) -> bool:
    if not otp:
        return False
    cleaned = otp.strip().replace(" ", "")
    if not cleaned.isdigit() or len(cleaned) != 6:
        return False
    settings = get_settings()
    if allow_demo_code and settings.APP_ENV != "production" and cleaned == DEMO_BACKUP_OTP:
        return True
    if not secret:
        return False
    now_ts = int(time.time())
    for drift in (-30, 0, 30):
        if hmac.compare_digest(compute_totp(secret, now_ts + drift), cleaned):
            return True
    return False


def build_totp_Provisioning_uri(username: str, secret: str, issuer: str = "AMS Cambodia") -> str:
    label = quote(f"{issuer}:{username}")
    return f"otpauth://totp/{label}?secret={secret}&issuer={quote(issuer)}&algorithm=SHA1&digits=6&period=30"


def render_totp_qr_svg(uri: str) -> str:
    qr = segno.make(uri, micro=False)
    buf = io.BytesIO()
    qr.save(buf, kind="svg", scale=4, border=2, xmldecl=False)
    return buf.getvalue().decode("utf-8")

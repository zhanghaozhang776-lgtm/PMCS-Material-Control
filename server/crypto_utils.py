import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from pathlib import Path
from cryptography.fernet import Fernet

BASE_DIR = Path(__file__).resolve().parent.parent
_ENV_KEY_FILE = (os.environ.get("PMCS_SECRET_KEY_PATH") or "").strip()
KEY_FILE = Path(_ENV_KEY_FILE) if _ENV_KEY_FILE else (BASE_DIR / "config" / "secret.key")


def _load_or_create_key() -> bytes:
    KEY_FILE.parent.mkdir(parents=True, exist_ok=True)
    if KEY_FILE.exists():
        raw = KEY_FILE.read_bytes().strip()
        if raw:
            return raw
    key = Fernet.generate_key()
    KEY_FILE.write_bytes(key)
    return key


_FERNET = Fernet(_load_or_create_key())
_TOKEN_SECRET = hashlib.sha256(_load_or_create_key()).digest()


def encrypt_sap_password(plain: str) -> str:
    if not plain:
        return ""
    return _FERNET.encrypt(plain.encode("utf-8")).decode("utf-8")


def decrypt_sap_password(token: str) -> str:
    if not token:
        return ""
    try:
        return _FERNET.decrypt(token.encode("utf-8")).decode("utf-8")
    except Exception:
        # 灾备恢复缺 secret.key 或密文损坏时不崩溃整条队列，返回空串由上层提示重新绑定
        return "" 


def hash_login_password(password: str, salt: str | None = None) -> str:
    if salt is None:
        salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 120_000)
    return f"{salt}${base64.b64encode(dk).decode('ascii')}"


def verify_login_password(password: str, stored: str) -> bool:
    if not stored or "$" not in stored:
        return False
    salt, _ = stored.split("$", 1)
    return hmac.compare_digest(hash_login_password(password, salt), stored)


def password_fingerprint(password_hash: str) -> str:
    return hashlib.sha256((password_hash or "").encode("utf-8")).hexdigest()[:12]


def create_session_token(user_id: int, username: str, role: str, ttl_sec: int = 86400 * 7, pwd_fp: str = "") -> str:
    payload = {
        "uid": user_id,
        "u": username,
        "r": role,
        "pf": pwd_fp or "",
        "exp": int(time.time()) + ttl_sec,
    }
    raw = base64.urlsafe_b64encode(json.dumps(payload, separators=(",", ":")).encode("utf-8")).decode("ascii")
    sig = hmac.new(_TOKEN_SECRET, raw.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{raw}.{sig}"


def verify_session_token(token: str) -> dict | None:
    if not token or "." not in token:
        return None
    raw, sig = token.rsplit(".", 1)
    expected = hmac.new(_TOKEN_SECRET, raw.encode("ascii"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, expected):
        return None
    try:
        data = json.loads(base64.urlsafe_b64decode(raw.encode("ascii")).decode("utf-8"))
        if int(data.get("exp", 0)) < int(time.time()):
            return None
        return data
    except Exception:
        return None

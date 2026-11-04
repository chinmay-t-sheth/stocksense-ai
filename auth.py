import os
import hashlib
import re
import bcrypt
from datetime import datetime, timedelta
from typing import Optional
from jose import JWTError, jwt
from fastapi import HTTPException, Security
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from database import User

SECRET_KEY = os.getenv("SECRET_KEY")
ALGORITHM = "HS256"
ACCESS_TOKEN_EXPIRE_HOURS = 24
TOKEN_ISSUER = "stocksense"
TOKEN_AUDIENCE = "stocksense-api"

security = HTTPBearer(auto_error=False)

def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("ascii")

def verify_password(password: str, password_hash: str) -> bool:
    if re.fullmatch(r"[0-9a-f]{64}", password_hash or ""):
        return hashlib.sha256(password.encode()).hexdigest() == password_hash
    try:
        return bcrypt.checkpw(password.encode("utf-8"), password_hash.encode("ascii"))
    except (ValueError, TypeError, AttributeError):
        return False

def _secret(secret: Optional[str] = None) -> str:
    value = secret or SECRET_KEY
    if not value or len(value) < 32:
        raise RuntimeError("SECRET_KEY must be configured with at least 32 characters")
    return value


def create_access_token(data: dict, expires_delta: Optional[timedelta] = None,
                        secret: Optional[str] = None):
    to_encode = data.copy()
    expire = datetime.utcnow() + (expires_delta or timedelta(hours=ACCESS_TOKEN_EXPIRE_HOURS))
    to_encode.update({"exp": expire, "iss": TOKEN_ISSUER, "aud": TOKEN_AUDIENCE})
    return jwt.encode(to_encode, _secret(secret), algorithm=ALGORITHM)


def get_token_payload(token: str, secret: Optional[str] = None) -> Optional[dict]:
    try:
        return jwt.decode(
            token, _secret(secret), algorithms=[ALGORITHM],
            issuer=TOKEN_ISSUER, audience=TOKEN_AUDIENCE,
        )
    except (JWTError, RuntimeError):
        return None


def is_admin_token(token: str, secret: Optional[str] = None) -> bool:
    payload = get_token_payload(token, secret=secret)
    return bool(payload and payload.get("is_admin") is True)

def get_current_user(credentials: HTTPAuthorizationCredentials = Security(security)):
    if credentials is None:
        return None
    try:
        payload = get_token_payload(credentials.credentials)
        if not payload:
            return None
        username = payload.get("sub")
        return username
    except JWTError:
        return None

def require_auth(credentials: HTTPAuthorizationCredentials = Security(security)):
    user = get_current_user(credentials)
    if not user:
        raise HTTPException(status_code=401, detail="Invalid or missing token")
    return user


def require_admin(credentials: HTTPAuthorizationCredentials = Security(security)):
    if credentials is None or not is_admin_token(credentials.credentials):
        raise HTTPException(status_code=403, detail="Administrator access required")
    payload = get_token_payload(credentials.credentials)
    return payload.get("sub")

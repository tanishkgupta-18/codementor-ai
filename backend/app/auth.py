from argon2 import PasswordHasher
from jose import jwt, JWTError
from datetime import datetime, timedelta, timezone
from fastapi import Header, HTTPException
import os
import logging
from dotenv import load_dotenv

load_dotenv()
logger = logging.getLogger(__name__)

# Enforce secure SECRET_KEY configuration
SECRET_KEY = os.getenv("SECRET_KEY")
if not SECRET_KEY:
    logger.warning("SECURITY WARNING: 'SECRET_KEY' environment variable not set. Falling back to default development key.")
    SECRET_KEY = "codementor-secure-jwt-secret-key-prod-random-256-change-in-production"

if len(SECRET_KEY) < 32:
    logger.warning("SECURITY WARNING: SECRET_KEY is shorter than 32 characters. Consider using a 256-bit cryptographically secure key.")

ALGORITHM = "HS256"
ACCESS_TOKEN_EXPIRE_MINUTES = 60 * 24

ph = PasswordHasher()


def hash_password(password: str) -> str:
    """Hashes a plaintext password using Argon2id with memory-hard parameters."""
    if not password:
        raise ValueError("Password cannot be empty")
    return ph.hash(password)


def verify_password(plain: str, hashed: str) -> bool:
    """Verifies a plaintext password against an Argon2id hash in constant time."""
    try:
        ph.verify(hashed, plain)
        return True
    except Exception:
        return False


def create_token(data: dict) -> str:
    """Encodes JWT claims with normalized email and UTC expiration timestamp."""
    to_encode = data.copy()
    if "email" in to_encode:
        to_encode["email"] = to_encode["email"].strip().lower()
    expire = datetime.now(timezone.utc) + timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES)
    to_encode.update({
        "exp": expire,
        "iat": datetime.now(timezone.utc)
    })
    return jwt.encode(to_encode, SECRET_KEY, algorithm=ALGORITHM)


def get_current_user(authorization: str = Header(...)) -> str:
    """
    FastAPI dependency that parses and validates Bearer token claims.
    Returns the authenticated user's email address.
    """
    try:
        parts = authorization.strip().split(" ")
        if len(parts) != 2 or parts[0].lower() != "bearer":
            raise HTTPException(
                status_code=401,
                detail="Invalid authorization header format. Expected 'Bearer <token>'"
            )
        token = parts[1]
        data = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
        email = data.get("email")
        if not email:
            raise HTTPException(
                status_code=401,
                detail="Token payload missing email identifier claim"
            )
        return email.strip().lower()
    except HTTPException:
        raise
    except JWTError:
        raise HTTPException(status_code=401, detail="Invalid or expired authentication token")
    except Exception:
        raise HTTPException(status_code=401, detail="Authentication failed")

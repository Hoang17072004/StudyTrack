import base64
import hashlib
import os
from urllib.parse import urlparse

from dotenv import load_dotenv

load_dotenv()

CLIENT_ID = os.getenv("CLIENT_ID", "").strip()
CLIENT_SECRET = os.getenv("CLIENT_SECRET", "").strip()
TENANT_ID = os.getenv("TENANT_ID", "").strip()
AUTHORITY = os.getenv(
    "AUTHORITY",
    "https://login.microsoftonline.com/{}".format(TENANT_ID or "common"),
).rstrip("/")
REDIRECT_PATH = os.getenv("REDIRECT_PATH", "/getAToken").strip()
PUBLIC_BASE_URL = os.getenv("PUBLIC_BASE_URL", "http://localhost:5000").rstrip("/")
PUBLIC_HOST = urlparse(PUBLIC_BASE_URL).hostname
TRUSTED_HOSTS = (
    ["localhost", "127.0.0.1"]
    if PUBLIC_HOST in {"localhost", "127.0.0.1"}
    else [PUBLIC_HOST]
)

FLASK_SECRET_KEY = os.getenv("FLASK_SECRET_KEY", "").strip()
if len(FLASK_SECRET_KEY) < 32:
    raise RuntimeError(
        "FLASK_SECRET_KEY must contain at least 32 characters. "
        "Generate one and add it to the local .env file."
    )

TOKEN_CACHE_ENCRYPTION_KEY = os.getenv("TOKEN_CACHE_ENCRYPTION_KEY", "").strip()
if not TOKEN_CACHE_ENCRYPTION_KEY:
    key_material = hashlib.sha256(
        (FLASK_SECRET_KEY + ":msal-token-cache").encode("utf-8")
    ).digest()
    TOKEN_CACHE_ENCRYPTION_KEY = base64.urlsafe_b64encode(key_material).decode("ascii")

ADMIN_UPN = os.getenv(
    "ADMIN_UPN", "hoang@DMCINDUSTRIE.onmicrosoft.com"
).strip()

DATABASE_HOST = os.getenv("DB_HOST", "127.0.0.1").strip()
DATABASE_PORT = int(os.getenv("DB_PORT", "3306"))
DATABASE_NAME = os.getenv("DB_NAME", "").strip()
DATABASE_USER = os.getenv("DB_USER", "").strip()
DATABASE_PASSWORD = os.getenv("DB_PASSWORD", "")

SESSION_COOKIE_SECURE = os.getenv("SESSION_COOKIE_SECURE", "false").casefold() in {
    "1",
    "true",
    "yes",
}
MAX_CONTENT_LENGTH = 2 * 1024 * 1024

if not REDIRECT_PATH.startswith("/") or REDIRECT_PATH.startswith("//"):
    raise RuntimeError("REDIRECT_PATH must be an absolute path on this application.")
if not PUBLIC_BASE_URL.startswith(("https://", "http://localhost", "http://127.0.0.1")):
    raise RuntimeError("PUBLIC_BASE_URL must use HTTPS except for local development.")
if not PUBLIC_HOST:
    raise RuntimeError("PUBLIC_BASE_URL must include a valid host.")
if PUBLIC_BASE_URL.startswith("https://") and not SESSION_COOKIE_SECURE:
    raise RuntimeError(
        "Set SESSION_COOKIE_SECURE=true when PUBLIC_BASE_URL uses HTTPS."
    )
if not DATABASE_NAME or not DATABASE_USER or not DATABASE_PASSWORD:
    raise RuntimeError(
        "Set DB_NAME, DB_USER and a non-empty DB_PASSWORD in the local .env file. "
        "Use a dedicated MySQL account rather than root."
    )

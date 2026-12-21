"""Isolate pytest from real .env files, paid providers and non-local databases."""
import os
from pathlib import Path
from urllib.parse import urlparse

from dotenv import dotenv_values

# Read only the committed template. The real .env is never loaded by pytest.
root = Path(__file__).resolve().parent.parent
for name, value in dotenv_values(root / ".env.example").items():
    os.environ[name] = value or ""
os.environ.update(
    PYTHON_DOTENV_DISABLED="1", AWS_EC2_METADATA_DISABLED="true",
    AWS_ACCESS_KEY_ID="testing", AWS_SECRET_ACCESS_KEY="testing", AWS_SESSION_TOKEN="",
)
for name in ("AWS_PROFILE", "AWS_DEFAULT_PROFILE", "AWS_WEB_IDENTITY_TOKEN_FILE", "AWS_ROLE_ARN"):
    os.environ.pop(name, None)

redis_url = os.getenv("TEST_RATE_LIMIT_REDIS_URL")
if redis_url and urlparse(redis_url).hostname not in {"localhost", "127.0.0.1", "::1"}:
    raise RuntimeError("TEST_RATE_LIMIT_REDIS_URL must point to the disposable local test Redis.")

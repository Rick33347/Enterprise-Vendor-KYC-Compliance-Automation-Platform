"""Central, environment-driven configuration.

Defaults reproduce the previous behaviour when the API is started from the
`backend/` directory, but no longer depend on the current working directory.
"""
import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parents[2]  # .../backend
load_dotenv(BASE_DIR / ".env")

DATABASE_URL: str = os.getenv("DATABASE_URL", f"sqlite:///{BASE_DIR / 'kyc_compliance.db'}")
UPLOAD_ROOT: Path = Path(os.getenv("UPLOAD_ROOT", str(BASE_DIR / "uploads")))
VENDOR_UPLOAD_ROOT: Path = UPLOAD_ROOT / "vendors"

CORS_ORIGINS: list[str] = [
    origin.strip()
    for origin in os.getenv(
        "CORS_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173"
    ).split(",")
    if origin.strip()
]

GROQ_API_KEY: str | None = os.getenv("GROQ_API_KEY")
LLM_MODEL: str = os.getenv("LLM_MODEL", "openai/gpt-oss-20b")

"""Configuration management for FinPilot."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def _load_dotenv(env_path: Path) -> None:
    """Load key=value pairs from a .env file into os.environ if unset."""
    if not env_path.exists():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


@dataclass
class Settings:
    """Application settings loaded from environment variables."""

    base_dir: Path
    db_path: Path
    uploads_dir: Path
    exports_dir: Path
    gemini_api_key: str
    gemini_model: str
    tax_rate: float
    receipt_required_threshold: float
    currency_symbol: str = "₹"

    @classmethod
    def load(cls, base_dir: Path | None = None) -> "Settings":
        root = Path(base_dir) if base_dir else Path.cwd()
        _load_dotenv(root / ".env")

        db_raw = os.environ.get("FINPILOT_DB_PATH", "finpilot.db")
        db_path = Path(db_raw) if Path(db_raw).is_absolute() else root / db_raw

        uploads_dir = root / "uploads"
        exports_dir = root / "exports"
        uploads_dir.mkdir(parents=True, exist_ok=True)
        exports_dir.mkdir(parents=True, exist_ok=True)

        return cls(
            base_dir=root,
            db_path=db_path,
            uploads_dir=uploads_dir,
            exports_dir=exports_dir,
            gemini_api_key=os.environ.get("GEMINI_API_KEY", "").strip(),
            gemini_model=os.environ.get("GEMINI_MODEL", "gemini-2.5-flash").strip()
            or "gemini-2.5-flash",
            tax_rate=float(os.environ.get("FINPILOT_TAX_RATE", "0.25")),
            receipt_required_threshold=float(
                os.environ.get("FINPILOT_RECEIPT_THRESHOLD", "5000.0")
            ),
            currency_symbol=os.environ.get("FINPILOT_CURRENCY_SYMBOL", "₹"),
        )

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

PLACEHOLDER_KEYS = {
    "",
    "your_b3iq_project_key_for_local_dev_only",
    "changeme",
    "in-sandbox",
}


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    b3iq_api_url: str
    b3iq_api_key: str
    b3iq_model: str
    data_dir: Path
    sandbox_id: str | None
    demo_mode: bool
    request_timeout_s: float = 40.0
    sandbox_timeout_s: int = 180

    @property
    def db_path(self) -> Path:
        return self.data_dir / "market.db"

    @property
    def has_explicit_api_key(self) -> bool:
        return self.b3iq_api_key.strip() not in PLACEHOLDER_KEYS


def load_settings() -> Settings:
    api_url = (
        os.getenv("B3IQ_API_URL")
        or os.getenv("B3OS_API_URL")
        or "http://127.0.0.1:7700"
    ).rstrip("/")
    api_key = (
        os.getenv("B3IQ_API_KEY")
        or os.getenv("B3OS_API_KEY")
        or ""
    ).strip()
    model = (os.getenv("B3IQ_MODEL") or "b3os/default").strip()
    data_dir = Path(os.getenv("DATA_DIR") or "./data").expanduser()
    sandbox_id = (
        os.getenv("B3IQ_SANDBOX_ID")
        or os.getenv("B3OS_SANDBOX_ID")
        or ""
    ).strip() or None
    demo_mode = _env_bool("DEMO_MODE", False)
    return Settings(
        b3iq_api_url=api_url,
        b3iq_api_key=api_key,
        b3iq_model=model,
        data_dir=data_dir,
        sandbox_id=sandbox_id,
        demo_mode=demo_mode,
    )

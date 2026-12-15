from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    b3iq_model: str
    data_dir: Path
    sandbox_id: str | None
    demo_mode: bool
    request_timeout_s: float = 40.0
    sandbox_timeout_s: int = 180

    @property
    def db_path(self) -> Path:
        return self.data_dir / "market.db"


def load_settings() -> Settings:
    model = (os.getenv("B3IQ_MODEL") or "b3os/default").strip()
    data_dir = Path(os.getenv("DATA_DIR") or "./data").expanduser()
    sandbox_id = (
        os.getenv("B3IQ_SANDBOX_ID")
        or os.getenv("B3OS_SANDBOX_ID")
        or ""
    ).strip() or None
    demo_mode = _env_bool("DEMO_MODE", False)
    return Settings(
        b3iq_model=model,
        data_dir=data_dir,
        sandbox_id=sandbox_id,
        demo_mode=demo_mode,
    )

"""Configuración global de runtime (entorno + rutas Linux/Windows)."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def _default_data_dir() -> Path:
    if os.name != "nt" and Path("/var/lib/pricehunter").exists():
        return Path("/var/lib/pricehunter")
    return Path.cwd() / "data"


@dataclass(frozen=True)
class RuntimeConfig:
    host: str
    port: int
    data_dir: Path
    db_path: Path
    log_level: str
    env_gemini_api_key: str
    disable_scheduler: bool

    @classmethod
    def from_env(cls) -> "RuntimeConfig":
        data_dir = Path(os.environ.get("PRICEHUNTER_DATA_DIR", str(_default_data_dir())))
        db_path = Path(os.environ.get("PRICEHUNTER_DB_PATH", str(data_dir / "pricehunter.db")))
        return cls(
            host=os.environ.get("PRICEHUNTER_HOST", "0.0.0.0"),
            port=int(os.environ.get("PRICEHUNTER_PORT", "8765")),
            data_dir=data_dir,
            db_path=db_path,
            log_level=os.environ.get("PRICEHUNTER_LOG_LEVEL", "INFO").upper(),
            env_gemini_api_key=os.environ.get("GEMINI_API_KEY", "").strip(),
            disable_scheduler=os.environ.get("PRICEHUNTER_DISABLE_SCHEDULER", "0") == "1",
        )

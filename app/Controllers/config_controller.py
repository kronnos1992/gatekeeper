from __future__ import annotations

from fastapi import APIRouter

from app.Models.config import allowed_config_names, default_config_path, load_system_config

router = APIRouter(prefix="/api", tags=["config"])


@router.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/config")
async def get_config() -> dict[str, object]:
    config = load_system_config()
    return {
        "name": config.name,
        "base_url": config.base_url,
        "api_base": config.api_base,
        "path": str(default_config_path()),
        "configs": allowed_config_names(),
    }


@router.get("/configs")
async def list_configs() -> dict[str, list[str]]:
    return {"configs": allowed_config_names()}

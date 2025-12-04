# app/core/runtime_cfg.py
from pydantic import BaseModel, Field

from .config import (
    OCR_LANG_DEFAULT,
    OCR_WORKERS_DEFAULT,
)


class OCRRuntimeCfg(BaseModel):
    lang: str = Field(default=OCR_LANG_DEFAULT, min_length=2)
    workers: int = Field(default=OCR_WORKERS_DEFAULT, ge=1, le=128)


class RuntimeConfig(BaseModel):
    """
    Живой конфиг сервиса, который можно крутить через API (только OCR).
    """
    ocr: OCRRuntimeCfg = OCRRuntimeCfg()


_RUNTIME_CFG = RuntimeConfig()


def get_runtime_cfg() -> RuntimeConfig:
    """
    Текущий runtime-конфиг.
    """
    return _RUNTIME_CFG


def set_runtime_cfg(new_cfg: RuntimeConfig) -> RuntimeConfig:
    """
    Полная замена runtime-конфига.
    """
    global _RUNTIME_CFG
    _RUNTIME_CFG = new_cfg
    return _RUNTIME_CFG


def update_ocr_cfg(lang: str | None = None, workers: int | None = None) -> RuntimeConfig:
    """
    Частичное обновление OCR-конфига.
    """
    global _RUNTIME_CFG
    data = _RUNTIME_CFG.model_dump()
    if lang is not None:
        data["ocr"]["lang"] = lang
    if workers is not None:
        data["ocr"]["workers"] = workers
    _RUNTIME_CFG = RuntimeConfig(**data)
    return _RUNTIME_CFG

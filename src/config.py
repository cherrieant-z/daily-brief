# -*- coding: utf-8 -*-
"""全局配置：读取 .env，推导站点地址与路径。"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
DOCS = ROOT / "docs"
WEB = ROOT / "web"
TEMPLATES = ROOT / "templates"
AUDIO = DOCS / "audio"
DATA = DOCS / "data"
ARCHIVE = DOCS / "d"

load_dotenv(ROOT / ".env")


def _env(name: str, default: str = "") -> str:
    value = os.getenv(name)
    if value is None or not value.strip():
        return default
    return value.strip()


def _site_url() -> str:
    """优先 SITE_URL，其次从 GitHub Actions 环境推导 Pages 地址。"""
    explicit = _env("SITE_URL").rstrip("/")
    if explicit:
        return explicit
    repo = _env("GITHUB_REPOSITORY")
    if repo and "/" in repo:
        owner, name = repo.split("/", 1)
        if name.lower() == f"{owner.lower()}.github.io":
            return f"https://{owner}.github.io"
        return f"https://{owner}.github.io/{name}"
    return ""


@dataclass(frozen=True)
class Config:
    llm_api_key: str = _env("LLM_API_KEY")
    llm_base_url: str = _env("LLM_BASE_URL", "https://api.deepseek.com").rstrip("/")
    llm_model: str = _env("LLM_MODEL", "deepseek-chat")
    voice: str = _env("TTS_VOICE", "zh-CN-YunxiNeural")
    rate: str = _env("TTS_RATE", "+0%")
    site_url: str = _site_url()
    keep_days: int = int(_env("KEEP_DAYS", "30"))
    max_candidates: int = int(_env("MAX_CANDIDATES", "120"))


CONFIG = Config()

TZ_NAME = "Asia/Shanghai"
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)

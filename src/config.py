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


def _flag(name: str, default: bool = True) -> bool:
    value = _env(name).lower()
    if not value:
        return default
    return value not in {"0", "off", "false", "no"}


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

    # 检索增强：Tavily 用于抓 X / TikTok / YouTube 等无公开接口的平台
    tavily_api_key: str = _env("TAVILY_API_KEY")

    voice: str = _env("TTS_VOICE", "zh-CN-YunxiNeural")
    rate: str = _env("TTS_RATE", "+0%")
    site_url: str = _site_url()

    # 音频存储：优先 GitHub Release，避免 mp3 进 git 历史
    github_token: str = _env("GH_TOKEN") or _env("GITHUB_TOKEN")
    github_repo: str = _env("GITHUB_REPOSITORY")
    audio_release_tag: str = _env("AUDIO_RELEASE_TAG", "audio")
    audio_base_url: str = _env("AUDIO_BASE_URL").rstrip("/")

    keep_days: int = int(_env("KEEP_DAYS", "14"))
    max_candidates: int = int(_env("MAX_CANDIDATES", "120"))
    # 7:30 国内晨间增量刷新，可用 MORNING_REFRESH=off 关闭
    morning_refresh: bool = _flag("MORNING_REFRESH", True)


CONFIG = Config()

TZ_NAME = "Asia/Shanghai"
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)

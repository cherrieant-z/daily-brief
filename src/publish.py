# -*- coding: utf-8 -*-
"""音频发布：走 GitHub Release 资产，避免 mp3 进入 git 历史。

为什么不直接放 docs/audio：
16 分钟音频约 5MB，一天一版，git 历史压不掉；一年 2GB，两年逼近仓库上限。
Release 资产不进版本历史，且支持 Range 请求，播客客户端与手机播放器都能正常拖动进度。

未配置 GH_TOKEN / GITHUB_REPOSITORY 时（本地调试）自动退化为相对路径，不影响预览。
"""
from __future__ import annotations

import httpx

from .config import CONFIG

API = "https://api.github.com"
UPLOAD = "https://uploads.github.com"
RELEASE_NAME = "音频归档"
RELEASE_BODY = (
    "本 Release 存放每日简报音频。\n\n"
    "音频按 `brief-YYYY-MM-DD.mp3` 命名，仅保留最近若干天，"
    "过期资产会被每日流水线自动清理，网页与播客订阅始终指向最新可用地址。"
)


def enabled() -> bool:
    return bool(CONFIG.github_token and CONFIG.github_repo)


def _headers() -> dict[str, str]:
    return {
        "Authorization": f"Bearer {CONFIG.github_token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def public_url(name: str) -> str:
    if CONFIG.audio_base_url:
        return f"{CONFIG.audio_base_url}/{name}"
    return f"https://github.com/{CONFIG.github_repo}/releases/download/{CONFIG.audio_release_tag}/{name}"


async def _ensure_release(client: httpx.AsyncClient) -> dict | None:
    tag = CONFIG.audio_release_tag
    resp = await client.get(f"{API}/repos/{CONFIG.github_repo}/releases/tags/{tag}", headers=_headers())
    if resp.status_code == 200:
        return resp.json()
    if resp.status_code != 404:
        return None
    created = await client.post(
        f"{API}/repos/{CONFIG.github_repo}/releases",
        headers=_headers(),
        json={"tag_name": tag, "name": RELEASE_NAME, "body": RELEASE_BODY,
              "draft": False, "prerelease": False},
    )
    return created.json() if created.status_code < 400 else None


async def _assets(client: httpx.AsyncClient, release_id: int) -> list[dict]:
    resp = await client.get(
        f"{API}/repos/{CONFIG.github_repo}/releases/{release_id}/assets?per_page=100",
        headers=_headers(),
    )
    return resp.json() if resp.status_code < 400 else []


async def _delete_asset(client: httpx.AsyncClient, asset_id: int) -> bool:
    resp = await client.delete(f"{API}/repos/{CONFIG.github_repo}/releases/assets/{asset_id}",
                               headers=_headers())
    return resp.status_code < 400


async def upload(path, name: str) -> str | None:
    """上传单个音频，返回公网地址；任何失败都返回 None 让调用方退化为本地路径。"""
    if not enabled():
        return None
    async with httpx.AsyncClient(timeout=300, follow_redirects=True) as client:
        release = await _ensure_release(client)
        if not release:
            return None
        release_id = release["id"]
        existing = await _assets(client, release_id)
        for asset in existing:
            if asset.get("name") == name:
                if not await _delete_asset(client, asset["id"]):
                    return None

        data = path.read_bytes()
        resp = await client.post(
            f"{UPLOAD}/repos/{CONFIG.github_repo}/releases/{release_id}/assets",
            headers={**_headers(), "Content-Type": "audio/mpeg"},
            params={"name": name},
            content=data,
        )
        if resp.status_code >= 400:
            return None
        return public_url(name)


async def prune(keep: set[str]) -> list[str]:
    """删除不在保留清单内的历史音频资产，返回被删除的名字。"""
    if not enabled():
        return []
    removed: list[str] = []
    async with httpx.AsyncClient(timeout=120) as client:
        release = await _ensure_release(client)
        if not release:
            return removed
        for asset in await _assets(client, release["id"]):
            name = asset.get("name") or ""
            if not name.startswith("brief-") or not name.endswith(".mp3"):
                continue
            if name in keep:
                continue
            if await _delete_asset(client, asset["id"]):
                removed.append(name)
    return removed

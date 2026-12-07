# -*- coding: utf-8 -*-
"""音频存储：Release 只做 Actions 内部备份，播放地址一律走 Pages。

为什么不再把 Release 地址直接给页面：
Release 的 download 地址会 302 到 release-assets.githubusercontent.com，
这个域名在国内网络普遍不可达，手机点播放会直接失败（12-07 实测：
带代理也 21 秒超时）。而 github.io 走 Pages CDN，国内可访问。

为什么也不把 mp3 提交进 git：
一天一版约 4.6MB，git 历史压不掉，一年 2GB。

所以采用「Release 存底 + 构建时回填 + Pages 分发」：
1. 当天生成 mp3 后上传 Release 做持久备份（不进 git）；
2. 每次构建先从 Release 把最近 N 天缺失的音频下载到 docs/audio/；
3. Pages 部署产物（artifact）天然包含 docs/audio/，手机从 github.io 取流。

未配置 GH_TOKEN / GITHUB_REPOSITORY 时（本地调试）跳过备份，音频留在本地 docs/audio。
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


async def download_missing(audio_dir, wanted: set[str]) -> list[str]:
    """把 Release 里存在、本地却缺失的音频回填到 docs/audio。

    Pages 只部署工作区里真实存在的文件，而 mp3 不入 git，
    所以每次构建（干净的 checkout）都必须先把历史音频拉回来，
    否则除当天之外的历史期数会 404。

    wanted 只包含当前仍被记录引用的文件名，避免把已过期资产重新拉回。
    """
    if not enabled() or not wanted:
        return []
    audio_dir.mkdir(parents=True, exist_ok=True)
    have = {p.name for p in audio_dir.glob("*.mp3")}
    todo = sorted(wanted - have)
    if not todo:
        return []

    fetched: list[str] = []
    async with httpx.AsyncClient(timeout=300, follow_redirects=True) as client:
        release = await _ensure_release(client)
        if not release:
            return []
        by_name = {a.get("name"): a for a in await _assets(client, release["id"])}

        async def one(name: str) -> str | None:
            asset = by_name.get(name)
            if not asset:
                return None
            # 用 API 资产地址 + octet-stream，比 browser_download_url 稳定（后者会跨域跳转）
            resp = await client.get(
                asset["url"],
                headers={**_headers(), "Accept": "application/octet-stream"},
            )
            if resp.status_code >= 400 or not resp.content:
                return None
            (audio_dir / name).write_bytes(resp.content)
            return name

        for name in todo:
            try:
                got = await one(name)
            except Exception:  # noqa: BLE001
                got = None
            if got:
                fetched.append(got)
    return fetched

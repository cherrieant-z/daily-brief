# -*- coding: utf-8 -*-
"""Tavily 检索：补齐 X / TikTok / YouTube 等没有免费公开接口的平台。

Tavily 免费额度 1000 次/月，本流水线每天 4 次检索（6:00 一轮 + 7:30 一轮的部分复用），
月消耗约 120-240 次，留足余量。未配置 TAVILY_API_KEY 时全部跳过，
对应频道由大模型如实写「今日无可核实热点」，不做任何编造。
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import Any

import httpx

from .config import CONFIG, USER_AGENT

TAVILY_ENDPOINT = "https://api.tavily.com/search"

# (频道, 查询语句, 限定域名, 时间范围)
SOCIAL_QUERIES: list[tuple[str, str, list[str], str]] = [
    (
        "x",
        "AI 模型发布 创业 融资 芯片 开源 讨论",
        ["x.com", "twitter.com"],
        "day",
    ),
    (
        "tiktok",
        "AI 工具 爆款 挑战 电商 短视频",
        ["tiktok.com"],
        "day",
    ),
    (
        "youtube",
        "AI 科技 评测 访谈 发布",
        ["youtube.com"],
        "day",
    ),
]


class TavilyError(RuntimeError):
    pass


def enabled() -> bool:
    return bool(CONFIG.tavily_api_key)


async def _search(
    client: httpx.AsyncClient,
    query: str,
    *,
    domains: list[str] | None = None,
    time_range: str = "day",
    days: int = 2,
    topic: str = "general",
    max_results: int = 6,
) -> list[dict[str, Any]]:
    payload: dict[str, Any] = {
        "api_key": CONFIG.tavily_api_key,
        "query": query,
        "search_depth": "basic",
        "topic": topic,
        "max_results": max_results,
        "include_answer": False,
        "include_raw_content": False,
    }
    # time_range 仅 general 支持，days 仅 news 支持，混用会被判参数错误
    if topic == "news":
        payload["days"] = days
    else:
        payload["time_range"] = time_range
    if domains:
        payload["include_domains"] = domains
    headers = {
        "Authorization": f"Bearer {CONFIG.tavily_api_key}",
        "Content-Type": "application/json",
    }
    resp = await client.post(TAVILY_ENDPOINT, json=payload, headers=headers, timeout=30)
    if resp.status_code >= 400:
        raise TavilyError(f"Tavily {resp.status_code}: {resp.text[:200]}")
    data = resp.json()
    results = data.get("results") or []
    out: list[dict[str, Any]] = []
    for item in results:
        url = (item.get("url") or "").strip()
        title = (item.get("title") or "").strip()
        if not url or not title:
            continue
        out.append({
            "title": title,
            "url": url,
            "content": (item.get("content") or "").strip(),
            "published": _parse_date(item.get("published_date")),
            "score": item.get("score") or 0,
        })
    return out


def _parse_date(value: Any) -> datetime:
    if isinstance(value, str) and value:
        for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
            try:
                return datetime.strptime(value[: len(fmt) + 2].strip(), fmt).replace(tzinfo=timezone.utc)
            except ValueError:
                continue
    return datetime.now(timezone.utc)


async def fetch_social() -> tuple[dict[str, list[dict[str, Any]]], list[str]]:
    """返回 {频道: [条目]} 与失败列表。任何单条失败都不致命。"""
    if not enabled():
        return {}, ["Tavily:未配置 TAVILY_API_KEY"]

    grouped: dict[str, list[dict[str, Any]]] = {}
    failures: list[str] = []
    headers = {"User-Agent": USER_AGENT}
    async with httpx.AsyncClient(headers=headers, follow_redirects=True) as client:
        async def one(channel: str, query: str, domains: list[str], time_range: str):
            try:
                return channel, await _search(client, query, domains=domains, time_range=time_range)
            except Exception as exc:  # noqa: BLE001
                failures.append(f"Tavily:{channel}:{exc}")
                return channel, []

        results = await asyncio.gather(*[one(c, q, d, t) for c, q, d, t in SOCIAL_QUERIES])
    for channel, items in results:
        if items:
            grouped[channel] = items
    return grouped, failures


async def fetch_opc_cases(days: int = 7) -> list[dict[str, Any]]:
    """一人公司案例：需要能查到获客/交付/变现细节，放宽到 7 天。"""
    if not enabled():
        return []
    async with httpx.AsyncClient(headers={"User-Agent": USER_AGENT}) as client:
        try:
            return await _search(
                client,
                "solo founder AI business revenue customers how they built one person company",
                topic="news",
                days=days,
                max_results=8,
            )
        except Exception:  # noqa: BLE001
            return []

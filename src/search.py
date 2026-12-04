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
        "AI model launch funding chip open source discussion announcement",
        ["x.com", "twitter.com"],
        "week",
    ),
    (
        "tiktok",
        "TikTok trending viral AI tools creators challenge",
        ["tiktok.com"],
        "week",
    ),
    (
        "youtube",
        "YouTube tech AI review interview viral video",
        ["youtube.com"],
        "week",
    ),
]

# X 的账号主页（x.com/某人）不是热点内容，只有 /status/ 才是具体推文
_X_STATUS = "/status/"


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
        if channel == "x":
            items = [i for i in items if _X_STATUS in (i.get("url") or "")]
        if items:
            grouped[channel] = items
    return grouped, failures


# 一人公司案例必须能查到收入、获客、成本等可核实细节，
# 泛化新闻检索只会拿到「一人公司正在崛起」这类综述，因此限定到案例库站点。
OPC_QUERIES: list[tuple[str, list[str]]] = [
    ("solo founder AI business revenue MRR customers how built", ["starterstory.com", "indiehackers.com"]),
    ("one person company profit customers acquisition pricing breakdown", ["starterstory.com", "indiehackers.com"]),
]


async def fetch_opc_cases(days: int = 30) -> list[dict[str, Any]]:
    """一人公司案例：需要能查到获客/交付/变现细节，放宽到 30 天并限定案例站点。"""
    if not enabled():
        return []
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    async with httpx.AsyncClient(headers={"User-Agent": USER_AGENT}) as client:
        for query, domains in OPC_QUERIES:
            try:
                rows = await _search(client, query, domains=domains,
                                     time_range="month", max_results=6)
            except Exception:  # noqa: BLE001
                continue
            for row in rows:
                url = row.get("url") or ""
                if not url or url in seen:
                    continue
                seen.add(url)
                out.append(row)
    return out

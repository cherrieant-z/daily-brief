# -*- coding: utf-8 -*-
"""多源采集：Google News RSS 定向检索 + 权威站点 RSS + GitHub Trending + HN
+ X 趋势榜 + Tavily（X / TikTok / YouTube / 一人公司案例）。

设计原则：
1. 任何单一源失败都不致命，只记日志；
2. 每条素材保留原始 URL 与来源名，供后续 LLM 只能"选号"不能"造链接"；
3. 新闻类只保留 36 小时内，社媒与案例类放宽到 72 小时 / 7 天。
"""
from __future__ import annotations

import asyncio
import html
import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

import feedparser
import httpx
from bs4 import BeautifulSoup

from . import search
from .config import USER_AGENT

CST = timezone(timedelta(hours=8))
MAX_AGE_HOURS = 36

GOOGLE_NEWS = "https://news.google.com/rss/search"

# (频道, 查询语句, 语言区)
GOOGLE_QUERIES: list[tuple[str, str, str]] = [
    ("ai", "人工智能 大模型 when:1d", "zh"),
    ("ai", "OpenAI when:1d", "zh"),
    ("ai", "英伟达 算力 when:1d", "zh"),
    ("ai", "AI model launch when:1d", "en"),
    ("econ", "美联储 when:1d", "zh"),
    ("econ", "通胀 利率 when:1d", "zh"),
    ("econ", "关税 贸易 when:1d", "zh"),
    ("econ", "Federal Reserve inflation when:1d", "en"),
    ("macro", "央行 货币政策 when:1d", "zh"),
    ("macro", "中国经济 数据 when:1d", "zh"),
    ("macro", "财政 政策 会议 when:1d", "zh"),
    ("opc", "一人公司 when:1d", "zh"),
    ("opc", "独立开发者 when:1d", "zh"),
    ("opc", "solo founder business when:1d", "en"),
    ("industry", "工业互联网 when:1d", "zh"),
    ("industry", "智能制造 when:1d", "zh"),
    ("youtube", "YouTube when:1d", "zh"),
    ("youtube", "YouTube 科技 when:1d", "zh"),
    ("x", "X 平台 马斯克 when:1d", "zh"),
    ("x", "推特 热议 when:1d", "zh"),
    ("tiktok", "TikTok 热门 when:1d", "zh"),
    ("tiktok", "TikTok 电商 when:1d", "zh"),
]

# Google News 大面积不可达时的备用检索通道。
# 只在主通道失败过半时启用，避免平时白烧 Tavily 额度（免费版 1000 次/月）。
# 每条查询刻意写宽，一次覆盖多个细分主题：8 次/天，月耗约 240 次。
TAVILY_TOPICS: list[tuple[str, str]] = [
    ("ai", "AI model release OpenAI Anthropic Google DeepMind Nvidia compute news"),
    ("ai", "人工智能 大模型 发布 算力 智能体 最新进展"),
    ("econ", "Federal Reserve inflation interest rate treasury global markets"),
    ("econ", "全球经济 美联储 通胀 关税 大宗商品 最新"),
    ("macro", "中国 央行 货币政策 财政 经济数据 统计局 最新"),
    ("opc", "solo founder one person business AI revenue customers case study"),
    ("industry", "工业互联网 智能制造 工业大模型 制造业 数字化 最新"),
    ("tiktok", "TikTok YouTube trending viral videos this week"),
]

# X 趋势里只保留与科技/商业相关的词，过滤体育娱乐噪声
X_KEYWORDS = (
    "ai", "gpt", "openai", "anthropic", "model", "chip", "nvidia", "llm", "agent",
    "startup", "tech", "crypto", "tesla", "apple", "google", "meta", "launch",
    "人工智能", "大模型", "芯片", "算力", "创业", "融资", "发布", "开源", "机器人",
)

# (频道, RSS 地址, 来源名)
CURATED_FEEDS: list[tuple[str, str, str]] = [
    ("ai", "https://techcrunch.com/feed/", "TechCrunch"),
    ("ai", "https://www.theverge.com/rss/index.xml", "The Verge"),
    ("ai", "https://feeds.arstechnica.com/arstechnica/technology-lab", "Ars Technica"),
    ("ai", "https://openai.com/news/rss.xml", "OpenAI"),
    ("ai", "https://deepmind.google/blog/rss.xml", "Google DeepMind"),
    ("ai", "https://huggingface.co/blog/feed.xml", "Hugging Face"),
    ("econ", "https://www.cnbc.com/id/20910258/device/rss/rss.html", "CNBC"),
    ("econ", "https://feeds.content.dowjones.io/public/rss/mw_topstories", "MarketWatch"),
    ("econ", "https://www.ft.com/rss/home", "Financial Times"),
    ("macro", "https://36kr.com/feed", "36氪"),
    ("ai", "https://www.jiqizhixin.com/rss", "机器之心"),
]

CHANNEL_LABEL = {
    "ai": "人工智能",
    "econ": "国际经济",
    "macro": "宏观政策",
    "opc": "一人公司",
    "industry": "工业互联",
    "youtube": "YouTube",
    "x": "X",
    "tiktok": "TikTok",
    "github": "GitHub",
    "tech": "科技社区",
}

TRACKING_PARAMS = {
    "utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content",
    "fbclid", "gclid", "ref", "spm", "share_token", "from",
}


@dataclass
class Item:
    title: str
    url: str
    source: str
    published: datetime
    summary: str = ""
    channel: str = "ai"
    sid: str = ""

    def to_prompt_line(self) -> str:
        ts = self.published.astimezone(CST).strftime("%m-%d %H:%M")
        body = re.sub(r"\s+", " ", self.summary)[:220]
        return f"[{self.sid}] ({self.source} | {ts}) {self.title}\n    {body}"


@dataclass
class GitHubProject:
    repo: str
    url: str
    description: str
    language: str
    stars_today: int
    stars_total: str


@dataclass
class RawBundle:
    items: list[Item] = field(default_factory=list)
    github: list[GitHubProject] = field(default_factory=list)
    x_trends: list[str] = field(default_factory=list)
    youtube: list[Item] = field(default_factory=list)
    failures: list[str] = field(default_factory=list)
    # 采集过程中的降级说明（例如主通道不可达、已切备用通道），会写进构建日志
    notes: list[str] = field(default_factory=list)


def clean_text(raw: str, limit: int = 400) -> str:
    if not raw:
        return ""
    text = BeautifulSoup(html.unescape(raw), "html.parser").get_text(" ", strip=True)
    text = re.sub(r"\s+", " ", text)
    return text[:limit]


def normalize_url(url: str) -> str:
    try:
        parts = urlparse(url)
        query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
                 if k.lower() not in TRACKING_PARAMS]
        return urlunparse(parts._replace(query=urlencode(query), fragment=""))
    except Exception:
        return url


def title_key(title: str) -> str:
    return re.sub(r"[^\w\u4e00-\u9fa5]", "", title).lower()


def _parse_time(entry: Any) -> datetime | None:
    for key in ("published_parsed", "updated_parsed"):
        value = entry.get(key)
        if value:
            try:
                return datetime(*value[:6], tzinfo=timezone.utc)
            except Exception:
                continue
    return None


async def _fetch(client: httpx.AsyncClient, url: str, sem: asyncio.Semaphore) -> bytes | None:
    async with sem:
        try:
            resp = await client.get(url, timeout=20, follow_redirects=True)
            if resp.status_code >= 400:
                return None
            return resp.content
        except Exception:
            return None


def _entries_to_items(feed_bytes: bytes, channel: str, fallback_source: str) -> list[Item]:
    parsed = feedparser.parse(feed_bytes)
    out: list[Item] = []
    for entry in parsed.entries[:40]:
        title = clean_text(entry.get("title", ""), 200)
        link = entry.get("link", "")
        if not title or not link:
            continue
        published = _parse_time(entry) or datetime.now(timezone.utc)
        source = fallback_source
        if entry.get("source") and isinstance(entry["source"], dict):
            source = entry["source"].get("title") or fallback_source
        summary = clean_text(entry.get("summary", "") or entry.get("description", ""), 400)
        out.append(Item(
            title=title, url=normalize_url(link), source=source,
            published=published, summary=summary, channel=channel,
        ))
    return out


async def fetch_google_news(client: httpx.AsyncClient, sem: asyncio.Semaphore) -> tuple[list[Item], list[str]]:
    items: list[Item] = []
    failures: list[str] = []
    tasks = []
    for channel, query, lang in GOOGLE_QUERIES:
        if lang == "en":
            params = f"?q={httpx.QueryParams({'q': query})['q']}&hl=en-US&gl=US&ceid=US:en"
        else:
            params = f"?q={httpx.QueryParams({'q': query})['q']}&hl=zh-CN&gl=CN&ceid=CN:zh-Hans"
        tasks.append((channel, query, f"{GOOGLE_NEWS}{params}"))
    results = await asyncio.gather(*[_fetch(client, url, sem) for _, _, url in tasks])
    for (channel, query, _), content in zip(tasks, results):
        if not content:
            failures.append(f"GoogleNews:{query}")
            continue
        for item in _entries_to_items(content, channel, "Google News"):
            # Google News 标题形如「标题 - 来源」，剥离后缀
            if " - " in item.title and item.source and item.title.endswith(item.source):
                item.title = item.title[: -len(item.source) - 3].strip()
            items.append(item)
    return items, failures


async def fetch_via_tavily(client: httpx.AsyncClient,
                           sem: asyncio.Semaphore) -> tuple[list[Item], list[str]]:
    """备用检索通道：Google News 不可达时用 Tavily 拉同样主题。

    只在主通道失败过半时调用，平时不消耗 Tavily 额度。
    """
    if not search.enabled():
        return [], ["Tavily:未配置密钥"]
    items: list[Item] = []
    failures: list[str] = []

    async def one(channel: str, query: str) -> tuple[str, str, list[dict[str, Any]]]:
        async with sem:
            try:
                rows = await search._search(client, query, time_range="day", days=2, max_results=8)
            except Exception:  # noqa: BLE001
                rows = []
            return channel, query, rows

    results = await asyncio.gather(*[one(c, q) for c, q in TAVILY_TOPICS])
    for channel, query, rows in results:
        if not rows:
            failures.append(f"Tavily:{query[:24]}")
            continue
        for row in rows:
            url = normalize_url(row.get("url") or "")
            title = (row.get("title") or "").strip()
            if not url or not title:
                continue
            items.append(Item(
                title=title,
                url=url,
                source=urlparse(url).netloc.replace("www.", "") or "Tavily",
                published=row.get("published") or datetime.now(timezone.utc),
                summary=re.sub(r"\s+", " ", row.get("content") or "")[:400],
                channel=channel,
            ))
    return items, failures


async def fetch_curated(client: httpx.AsyncClient, sem: asyncio.Semaphore) -> tuple[list[Item], list[str]]:
    items: list[Item] = []
    failures: list[str] = []
    results = await asyncio.gather(*[_fetch(client, url, sem) for _, url, _ in CURATED_FEEDS])
    for (channel, url, name), content in zip(CURATED_FEEDS, results):
        if not content:
            failures.append(f"RSS:{name}")
            continue
        items.extend(_entries_to_items(content, channel, name))
    return items, failures


def _isolated_client(timeout: float = 30.0) -> httpx.AsyncClient:
    """独立连接池。

    Google News 整体不可达时代理会留下大量半死连接，复用同一个 client
    会让后续 GitHub / HN 请求收到 Server disconnected。每个独立站点单开一个池。
    """
    return httpx.AsyncClient(
        headers={"User-Agent": USER_AGENT, "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.6"},
        follow_redirects=True,
        timeout=timeout,
    )


async def fetch_github_trending() -> list[GitHubProject]:
    # 并发抓取时 GitHub 偶尔超时，重试一次；模块 5 没有数据就整段废掉，值得多等
    resp = None
    for attempt in range(3):
        try:
            async with _isolated_client(timeout=45) as c:
                resp = await c.get("https://github.com/trending?since=daily")
            if resp.status_code < 400:
                break
        except Exception:  # noqa: BLE001
            resp = None
    if resp is None or resp.status_code >= 400:
        return []
    try:
        soup = BeautifulSoup(resp.text, "html.parser")
        projects: list[GitHubProject] = []
        for row in soup.select("article.Box-row")[:15]:
            link = row.select_one("h2 a")
            if not link:
                continue
            repo = link.get_text(strip=True).replace(" ", "")
            desc_el = row.select_one("p")
            desc = desc_el.get_text(" ", strip=True) if desc_el else ""
            lang_el = row.select_one('[itemprop="programmingLanguage"]')
            lang = lang_el.get_text(strip=True) if lang_el else ""
            stars_today = 0
            for span in row.select("span"):
                text = span.get_text(" ", strip=True)
                if "stars today" in text:
                    digits = re.sub(r"[^\d]", "", text.split("stars")[0])
                    stars_today = int(digits or 0)
                    break
            total_el = row.select_one('a[href$="/stargazers"]')
            total = total_el.get_text(strip=True) if total_el else ""
            projects.append(GitHubProject(
                repo=repo, url=f"https://github.com/{repo}", description=desc,
                language=lang, stars_today=stars_today, stars_total=total,
            ))
        return projects
    except Exception:
        return []


async def fetch_hackernews() -> list[Item]:
    try:
        async with _isolated_client(timeout=20) as client:
            resp = await client.get("https://hacker-news.firebaseio.com/v0/topstories.json")
            ids = resp.json()[:12]

            async def one(sid: int) -> Item | None:
                try:
                    r = await client.get(f"https://hacker-news.firebaseio.com/v0/item/{sid}.json", timeout=12)
                    data = r.json() or {}
                    title = data.get("title")
                    if not title:
                        return None
                    return Item(
                        title=title,
                        url=data.get("url") or f"https://news.ycombinator.com/item?id={sid}",
                        source="Hacker News",
                        published=datetime.fromtimestamp(data.get("time", 0), tz=timezone.utc),
                        summary=f"Hacker News 首页，{data.get('score', 0)} 分，{data.get('descendants', 0)} 条讨论",
                        channel="tech",
                    )
                except Exception:  # noqa: BLE001
                    return None

            return [x for x in await asyncio.gather(*[one(i) for i in ids]) if x]
    except Exception:  # noqa: BLE001
        return []


async def fetch_x_trends() -> list[str]:
    """X 趋势榜仅作线索，过滤掉体育娱乐类噪声。"""
    trends: list[str] = []
    async with _isolated_client(timeout=25) as client:
        for region in ("china", "united-states"):
            try:
                resp = await client.get(f"https://trends24.in/{region}/")
                if resp.status_code >= 400:
                    continue
                soup = BeautifulSoup(resp.text, "html.parser")
                for anchor in soup.select("ol.trend-card__list a")[:20]:
                    name = anchor.get_text(" ", strip=True)
                    if not name or name in trends:
                        continue
                    if not any(k in name.lower() for k in X_KEYWORDS):
                        continue
                    trends.append(name)
            except Exception:  # noqa: BLE001
                continue
    return trends[:10]


def dedupe_and_filter(items: list[Item], max_age_hours: int = MAX_AGE_HOURS) -> list[Item]:
    cutoff = datetime.now(timezone.utc) - timedelta(hours=max_age_hours)
    seen_urls: set[str] = set()
    seen_titles: set[str] = set()
    kept: list[Item] = []
    for item in sorted(items, key=lambda x: x.published, reverse=True):
        if item.published < cutoff:
            continue
        key = title_key(item.title)
        if not key or len(key) < 6:
            continue
        if item.url in seen_urls or key in seen_titles:
            continue
        seen_urls.add(item.url)
        seen_titles.add(key)
        kept.append(item)
    return kept


PLATFORM_LABEL = {"x": "X", "tiktok": "TikTok", "youtube": "YouTube"}


def _social_items(grouped: dict[str, list[dict[str, Any]]]) -> list[Item]:
    out: list[Item] = []
    for channel, rows in grouped.items():
        for row in rows:
            summary = re.sub(r"\s+", " ", row.get("content") or "")[:300]
            out.append(Item(
                title=row["title"], url=normalize_url(row["url"]),
                source=PLATFORM_LABEL.get(channel, channel),
                published=row.get("published") or datetime.now(timezone.utc),
                summary=summary, channel=channel,
            ))
    return out


async def collect() -> RawBundle:
    headers = {"User-Agent": USER_AGENT, "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.6"}
    sem = asyncio.Semaphore(6)
    async with httpx.AsyncClient(headers=headers, follow_redirects=True) as client:
        gn, gn_fail = await fetch_google_news(client, sem)
        rss, rss_fail = await fetch_curated(client, sem)
        gh, hn, x = await asyncio.gather(
            fetch_github_trending(),
            fetch_hackernews(),
            fetch_x_trends(),
        )
        # 主通道失败过半，说明 Google News 整体不可达（多见于代理节点/规则问题），
        # 切 Tavily 补位，保证当天简报仍有足够素材，而不是静默变薄。
        backup: list[Item] = []
        backup_fail: list[str] = []
        notes: list[str] = []
        threshold = max(3, len(GOOGLE_QUERIES) // 2)
        if len(gn_fail) >= threshold:
            notes.append(
                f"Google News 主通道 {len(gn_fail)}/{len(GOOGLE_QUERIES)} 查询失败，已切 Tavily 备用检索"
            )
            backup, backup_fail = await fetch_via_tavily(client, sem)
            notes.append(f"Tavily 备用检索补入 {len(backup)} 条")
    social, social_fail = await search.fetch_social()
    opc_rows = await search.fetch_opc_cases()

    news = dedupe_and_filter(gn + rss + hn + backup)
    # 社媒热点按周检索（日窗口在这三个平台几乎抓不到东西），保留窗口同步放宽
    social_items = dedupe_and_filter(_social_items(social), max_age_hours=24 * 8)
    opc_items = dedupe_and_filter([
        Item(title=r["title"], url=normalize_url(r["url"]), source="案例检索",
             published=r.get("published") or datetime.now(timezone.utc),
             summary=re.sub(r"\s+", " ", r.get("content") or "")[:300], channel="opc")
        for r in opc_rows
    ], max_age_hours=24 * 8)

    youtube = [i for i in news + social_items if i.channel == "youtube"]
    items = dedupe_and_filter(news + social_items + opc_items, max_age_hours=24 * 8)
    return RawBundle(
        items=items, github=gh, x_trends=x,
        youtube=dedupe_and_filter(youtube, max_age_hours=24 * 8),
        failures=gn_fail + rss_fail + social_fail + backup_fail,
        notes=notes,
    )


def assign_ids(items: list[Item], limit: int) -> list[Item]:
    """按频道配额截断并分配稳定 id，供 LLM 引用。"""
    quotas = {"ai": 34, "econ": 24, "macro": 22, "opc": 18,
              "industry": 10, "youtube": 10, "x": 10, "tiktok": 10, "tech": 8}
    buckets: dict[str, list[Item]] = {}
    for item in items:
        buckets.setdefault(item.channel, []).append(item)
    picked: list[Item] = []
    for channel, bucket in buckets.items():
        picked.extend(bucket[: quotas.get(channel, 10)])
    picked.sort(key=lambda x: x.published, reverse=True)
    picked = picked[:limit]
    for idx, item in enumerate(picked, start=1):
        item.sid = f"s{idx:03d}"
    return picked


def summarize_bundle(bundle: RawBundle, items: list[Item]) -> dict[str, Any]:
    counts: dict[str, int] = {}
    for item in items:
        counts[item.channel] = counts.get(item.channel, 0) + 1
    return {
        "candidates": len(items),
        "by_channel": counts,
        "github": len(bundle.github),
        "x_trends": len(bundle.x_trends),
        "youtube": len(bundle.youtube),
        "failures": bundle.failures,
    }

# -*- coding: utf-8 -*-
"""渲染层：结构化 JSON → 播音稿 / 静态网页 / RSS / 索引。

同一份 brief 同时驱动页面与语音，避免两份稿子对不上。
事实句带编号角标可点击回原文；判断句统一标注【本刊判断】，不挂来源。
"""
from __future__ import annotations

import json
import shutil
from datetime import date as date_cls, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse
from xml.sax.saxutils import escape

from jinja2 import Environment, FileSystemLoader, select_autoescape

from .config import ARCHIVE, CONFIG, DATA, DOCS, TEMPLATES, WEB

WEEKDAYS = ["星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日"]
CN_NUM = ["一", "二", "三", "四", "五", "六"]
JUDGMENT_LABEL = "本刊判断"

# 语音里只念媒体名，不念文章标题：英文长标题用中文 TTS 念出来既难听也听不懂，
# 而链接本来也只能在页面上点。完整标题仍保留在网页的引用列表里。
MEDIA_NAMES = {
    "reuters.com": "路透社", "bloomberg.com": "彭博", "wsj.com": "华尔街日报",
    "ft.com": "金融时报", "nytimes.com": "纽约时报", "cnbc.com": "CNBC",
    "cnn.com": "CNN", "bbc.com": "BBC", "bbc.co.uk": "BBC",
    "apnews.com": "美联社", "theinformation.com": "The Information",
    "techcrunch.com": "TechCrunch", "theverge.com": "The Verge",
    "marketwatch.com": "MarketWatch", "investing.com": "英为财情",
    "indiehackers.com": "Indie Hackers", "starterstory.com": "Starter Story",
    "36kr.com": "36氪", "caixin.com": "财新", "yicai.com": "第一财经",
    "cls.cn": "财联社", "stcn.com": "证券时报", "nbd.com.cn": "每日经济新闻",
    "xinhuanet.com": "新华网", "people.com.cn": "人民网", "jiemian.com": "界面新闻",
    "sina.com.cn": "新浪", "sina.cn": "新浪", "163.com": "网易", "qq.com": "腾讯",
    "sohu.com": "搜狐", "eastmoney.com": "东方财富", "cs.com.cn": "中证网",
    "github.com": "GitHub", "x.com": "X", "twitter.com": "X",
    "youtube.com": "YouTube", "tiktok.com": "TikTok",
}

_TLDS = {"com", "cn", "net", "org", "co", "io", "gov", "edu", "hk", "tw", "jp", "uk", "me"}


def media_name(url: str) -> str:
    host = (urlparse(url).netloc or "").lower().replace("www.", "")
    for key, name in MEDIA_NAMES.items():
        if host.endswith(key):
            return name
    # 未收录的域名：去掉 TLD 后取主体，避免念出「cn」「k」这种子域碎片
    parts = [p for p in host.split(".") if p]
    while parts and parts[-1] in _TLDS:
        parts.pop()
    return parts[-1] if parts else (host or "原文")


# ---------------------------------------------------------------- 兼容层

def as_bullet(value: Any) -> dict[str, Any]:
    """把字符串或对象统一成 {text, kind, source_ids, sources, refs}。"""
    if isinstance(value, str):
        return {"text": value, "kind": "fact", "source_ids": [], "sources": [], "refs": []}
    if isinstance(value, dict):
        return {
            "text": value.get("text", ""),
            "kind": value.get("kind") or ("fact" if value.get("source_ids") else "judgment"),
            "source_ids": value.get("source_ids") or [],
            "sources": value.get("sources") or [],
            "refs": value.get("refs") or [],
        }
    return {"text": "", "kind": "fact", "source_ids": [], "sources": [], "refs": []}


def bullet_text(value: Any) -> str:
    return as_bullet(value)["text"]


def upgrade_brief(brief: dict[str, Any]) -> dict[str, Any]:
    """把旧版记录（字符串 bullet、无 tier）就地升级为当前结构。"""
    brief.setdefault("quote", {"text": "", "note": ""})
    features = []
    for feat in brief.get("features") or []:
        feat["tier"] = "secondary" if feat.get("tier") == "secondary" else "main"
        feat.setdefault("downgrade_note", "")
        feat["evolution"] = [as_bullet(x) for x in feat.get("evolution") or []]
        feat["context"] = [as_bullet(x) for x in feat.get("context") or []]
        feat.setdefault("sources", [])
        features.append(feat)
    brief["features"] = features
    brief.setdefault("tier_note", "")

    macro = brief.setdefault("macro", {})
    macro.setdefault("trends", [])
    macro.setdefault("briefs", [])
    for b in macro["briefs"]:
        b.setdefault("sources", [])

    opc = brief.setdefault("opc", {})
    opc.setdefault("sources", [])
    opc.setdefault("reusable", [])

    brief.setdefault("github", [])
    for group in brief.setdefault("quick", []):
        group.setdefault("empty_note", "")
        for entry in group.get("items") or []:
            entry.setdefault("sources", [])
    return brief


# ---------------------------------------------------------------- 文本工具

def fmt_duration(seconds: float) -> str:
    total = int(round(seconds))
    return f"{total // 60:02d}:{total % 60:02d}"


def date_display(date_str: str) -> str:
    d = date_cls.fromisoformat(date_str)
    return f"{d.year}年{d.month}月{d.day}日"


def short_date(date_str: str) -> str:
    d = date_cls.fromisoformat(date_str)
    return f"{d.month}月{d.day}日"


def _join(items: list[str]) -> str:
    return "".join(x if x.endswith(("。", "！", "？", "；")) else x + "。" for x in items)


def _audio_name(rec: dict[str, Any]) -> str:
    """从记录里取音频文件名。

    历史记录可能存的是 Release 绝对地址（release-assets 域名国内不可达），
    这里只取文件名，统一由 Pages 分发；若显式配置了 AUDIO_BASE_URL 才用外部地址。
    """
    url = (rec.get("audio") or {}).get("url") or ""
    return Path(url).name if url else ""


def audio_src(rec: dict[str, Any], base: str = "") -> str:
    name = _audio_name(rec)
    if not name:
        return ""
    if CONFIG.audio_base_url:
        return f"{CONFIG.audio_base_url}/{name}"
    return f"{base}audio/{name}"


def absolute_audio(rec: dict[str, Any]) -> str:
    name = _audio_name(rec)
    if not name:
        return ""
    if CONFIG.audio_base_url:
        return f"{CONFIG.audio_base_url}/{name}"
    site = CONFIG.site_url
    return f"{site}/audio/{name}" if site else f"audio/{name}"


def build_tts_text(record: dict[str, Any]) -> str:
    brief = record["brief"]
    d = date_cls.fromisoformat(record["date"])
    parts: list[str] = [f"{d.month}月{d.day}日，每日早间情报简报。"]

    parts.append("一、每日励志金句。")
    parts.append(f"「{brief['quote']['text']}」")
    parts.append(f"解读：{brief['quote']['note']}")

    parts.append("二、主打报道。")
    for idx, feat in enumerate(brief["features"]):
        parts.append(f"（{CN_NUM[idx]}）{feat['field']}：{feat['title']}。")
        if feat.get("tier") == "secondary":
            note = (feat.get("downgrade_note") or "今日无同等量级事件").rstrip("。")
            parts.append(f"本篇为次要报道，{note}。")
        if feat.get("dek"):
            parts.append(feat["dek"])
        parts.append("动态演变。")
        parts.extend(_speak_bullet(b) for b in feat["evolution"])
        parts.append("背景与长期影响。")
        parts.extend(_speak_bullet(b) for b in feat["context"])
        if feat.get("sources"):
            names = list(dict.fromkeys(media_name(s["url"]) for s in feat["sources"]))[:3]
            parts.append(f"来源：{'、'.join(names)}。")

    parts.append("三、国内外宏观大势分析及权威要闻简报。")
    parts.append(brief["macro"]["summary"])
    for idx, trend in enumerate(brief["macro"]["trends"]):
        parts.append(f"趋势{CN_NUM[idx]}，{trend['label']}。{trend['text']}")
    if brief["macro"]["briefs"]:
        parts.append("权威要闻。")
        for idx, item in enumerate(brief["macro"]["briefs"]):
            parts.append(f"{idx + 1}，{item['title']}。{item['text']}")

    opc = brief["opc"]
    parts.append("四、一人公司案例拆解。")
    parts.append(f"{opc['name']}。{opc.get('one_liner', '')}")
    for label, key in (("获客。", "acquisition"), ("交付。", "delivery"), ("变现。", "monetization")):
        if opc.get(key):
            parts.append(label + opc[key])
    if opc.get("reusable"):
        parts.append("可复用经验。" + _join(opc["reusable"]))

    parts.append("五、GitHub 热点项目。")
    for idx, repo in enumerate(brief["github"]):
        parts.append(f"{CN_NUM[idx]}，{repo['repo']}。{repo['what']}")
        if repo.get("tech"):
            parts.append(f"技术亮点：{repo['tech']}")
        if repo.get("usecase"):
            parts.append(f"适用场景：{repo['usecase']}")

    parts.append("六、简讯速览。")
    for group in brief["quick"]:
        parts.append(f"{group['channel']}。")
        if group.get("items"):
            parts.append(_join([entry["text"] for entry in group["items"]]))
        else:
            parts.append(group.get("empty_note") or "今日无可核实热点。")

    return "\n".join(p.strip() for p in parts if p and p.strip())


def _speak_bullet(bullet: Any) -> str:
    b = as_bullet(bullet)
    return f"{JUDGMENT_LABEL}，{b['text']}" if b["kind"] == "judgment" else b["text"]


# ---------------------------------------------------------------- 引用角标

def _attach_citations(brief: dict[str, Any]) -> None:
    for feat in brief["features"]:
        index: dict[str, int] = {}
        titles: dict[str, str] = {s["url"]: s["title"] for s in feat.get("sources") or []}
        for bucket in ("evolution", "context"):
            for bullet in feat[bucket]:
                refs: list[int] = []
                for src in bullet.get("sources") or []:
                    titles.setdefault(src["url"], src["title"])
                    number = index.setdefault(src["url"], len(index) + 1)
                    if number not in refs:
                        refs.append(number)
                bullet["refs"] = refs
        feat["cite_list"] = [
            {"n": n, "title": titles.get(url, "来源"), "url": url}
            for url, n in sorted(index.items(), key=lambda kv: kv[1])
        ]


# ---------------------------------------------------------------- 页面

def _env() -> Environment:
    env = Environment(
        loader=FileSystemLoader(str(TEMPLATES)),
        autoescape=select_autoescape(["html", "xml"]),
        trim_blocks=True,
        lstrip_blocks=True,
    )
    env.filters["fmt_duration"] = fmt_duration
    env.filters["human_time"] = _human_time
    env.filters["bullet_text"] = bullet_text
    env.filters["as_bullet"] = as_bullet
    return env


def _human_time(iso: str) -> str:
    try:
        return datetime.fromisoformat(iso).strftime("%Y-%m-%d %H:%M")
    except (ValueError, TypeError):
        return iso or ""


def _dates_nav(records: list[dict[str, Any]], active: str, base: str) -> list[dict[str, str]]:
    nav = []
    for rec in records:
        href = f"{base}index.html" if rec["date"] == records[0]["date"] else f"{base}d/{rec['date']}.html"
        nav.append({
            "date": rec["date"],
            "label": f"{short_date(rec['date'])} · {WEEKDAYS[date_cls.fromisoformat(rec['date']).weekday()]}",
            "href": href,
            "active": rec["date"] == active,
        })
    return nav


def render_site(records: list[dict[str, Any]]) -> None:
    """records 需按日期倒序，第一条为首页；每期都额外生成一个固定链接的归档页。"""
    env = _env()
    template = env.get_template("index.html.j2")
    ARCHIVE.mkdir(parents=True, exist_ok=True)

    def page_for(rec: dict[str, Any], base: str, is_latest: bool) -> str:
        _attach_citations(rec["brief"])
        return template.render(
            base=base,
            rec=rec,
            brief=rec["brief"],
            is_latest=is_latest,
            nav=_dates_nav(records, rec["date"], base),
            date_text=date_display(rec["date"]),
            weekday=WEEKDAYS[date_cls.fromisoformat(rec["date"]).weekday()],
            duration_text=fmt_duration(rec["audio"]["duration"]),
            audio_url=audio_src(rec, base),
            feed_url=f"{base}feed.xml",
            site_url=CONFIG.site_url,
            generated_at=rec.get("generated_at", ""),
            refreshed_at=rec.get("refreshed_at", ""),
        )

    for idx, rec in enumerate(records):
        archive_path = ARCHIVE / f"{rec['date']}.html"
        if idx == 0:
            (DOCS / "index.html").write_text(page_for(rec, "", True), encoding="utf-8")
            archive_path.write_text(page_for(rec, "../", True), encoding="utf-8")
        else:
            archive_path.write_text(page_for(rec, "../", False), encoding="utf-8")


def render_feed(records: list[dict[str, Any]]) -> str:
    site = CONFIG.site_url
    items = []
    for rec in records:
        pub = rec.get("generated_at") or f"{rec['date']}T06:10:00+08:00"
        link = f"{site}/d/{rec['date']}.html" if rec["date"] != records[0]["date"] else f"{site}/"
        desc = f"{rec['brief']['quote']['text']}｜{rec['brief']['features'][0]['title']}"
        items.append({
            "title": f"{short_date(rec['date'])}｜{rec['brief']['features'][0]['title']}",
            "link": link,
            "guid": f"morning-brief-{rec['date']}",
            "pub": pub,
            "desc": desc,
            "audio": absolute_audio(rec),
            "size": rec["audio"]["size"],
            "duration": fmt_duration(rec["audio"]["duration"]),
        })
    xml = ['<?xml version="1.0" encoding="UTF-8"?>',
           '<rss version="2.0" xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd">',
           "<channel>",
           "<title>每日早间情报简报</title>",
           f"<link>{escape(site)}/</link>",
           "<language>zh-CN</language>",
           "<description>每天 06:00 自动生成的调查型情报简报：AI、国际经济、宏观大势、"
           "一人公司、GitHub 热点与简讯速览，附中文语音播报。</description>",
           "<itunes:author>每日早间情报简报</itunes:author>",
           "<itunes:category text=\"News\"/>",
           "<itunes:explicit>false</itunes:explicit>",
           f'<itunes:image href="{escape(site)}/icons/icon-512.png"/>',
           f"<image><url>{escape(site)}/icons/icon-512.png</url>"
           f"<title>每日早间情报简报</title><link>{escape(site)}/</link></image>"]
    for it in items:
        xml.extend([
            "<item>",
            f"<title>{escape(it['title'])}</title>",
            f"<link>{escape(it['link'])}</link>",
            f"<guid isPermaLink=\"false\">{escape(it['guid'])}</guid>",
            f"<pubDate>{_rfc822(it['pub'])}</pubDate>",
            f"<description>{escape(it['desc'])}</description>",
            f'<enclosure url="{escape(it["audio"])}" length="{it["size"]}" type="audio/mpeg"/>',
            f"<itunes:duration>{it['duration']}</itunes:duration>",
            "</item>",
        ])
    xml.extend(["</channel>", "</rss>"])
    return "\n".join(xml)


def _rfc822(iso: str) -> str:
    from datetime import timedelta, timezone
    try:
        dt = datetime.fromisoformat(iso)
    except ValueError:
        dt = datetime.now(timezone(timedelta(hours=8)))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone(timedelta(hours=8)))
    return dt.strftime("%a, %d %b %Y %H:%M:%S %z")


def render_index_json(records: list[dict[str, Any]]) -> str:
    payload = [{
        "date": rec["date"],
        "title": rec["brief"]["features"][0]["title"],
        "quote": rec["brief"]["quote"]["text"],
        "duration": rec["audio"]["duration"],
        "audio": f"audio/{_audio_name(rec)}",
        "url": f"d/{rec['date']}.html",
    } for rec in records]
    return json.dumps(payload, ensure_ascii=False, indent=2)


def copy_web_assets() -> None:
    for name in ("style.css", "app.js", "manifest.json", "sw.js"):
        src = WEB / name
        if src.exists():
            shutil.copy(src, DOCS / name)
    icon_src = WEB / "icons"
    icon_dst = DOCS / "icons"
    icon_dst.mkdir(parents=True, exist_ok=True)
    for icon in icon_src.glob("*"):
        shutil.copy(icon, icon_dst / icon.name)

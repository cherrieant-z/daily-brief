# -*- coding: utf-8 -*-
"""渲染层：结构化 JSON → 播音稿 / 静态网页 / RSS / 索引。

同一份 brief 同时驱动页面与语音，避免两份稿子对不上。
"""
from __future__ import annotations

import json
import shutil
from datetime import date as date_cls, datetime
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

from jinja2 import Environment, FileSystemLoader, select_autoescape

from .config import ARCHIVE, AUDIO, CONFIG, DATA, DOCS, TEMPLATES, WEB

WEEKDAYS = ["星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日"]
CN_NUM = ["一", "二", "三", "四", "五", "六"]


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


def build_tts_text(record: dict[str, Any]) -> str:
    brief = record["brief"]
    d = date_cls.fromisoformat(record["date"])
    parts: list[str] = [f"{d.month}月{d.day}日，每日调查简报。"]

    parts.append("一、每日励志金句")
    parts.append(f"「{brief['quote']['text']}」")
    parts.append(f"解读：{brief['quote']['note']}")

    parts.append("二、主打报道")
    for idx, feat in enumerate(brief["features"]):
        parts.append(f"（{CN_NUM[idx]}）{feat['field']}：{feat['title']}")
        if feat.get("dek"):
            parts.append(feat["dek"])
        parts.append("动态演变。" + _join(feat["evolution"]))
        parts.append("背景与长期影响。" + _join(feat["context"]))
        if feat.get("sources"):
            names = "、".join(s["title"] for s in feat["sources"][:3])
            parts.append(f"来源：{names}。")

    parts.append("三、国内外宏观大势分析及权威要闻简报")
    parts.append(brief["macro"]["summary"])
    for idx, trend in enumerate(brief["macro"]["trends"]):
        parts.append(f"趋势{CN_NUM[idx]}，{trend['label']}。{trend['text']}")
    if brief["macro"]["briefs"]:
        parts.append("权威要闻。")
        for idx, item in enumerate(brief["macro"]["briefs"]):
            parts.append(f"{idx + 1}，{item['title']}。{item['text']}")

    opc = brief["opc"]
    parts.append("四、一人公司案例拆解")
    parts.append(f"{opc['name']}。{opc['one_liner']}")
    parts.append(f"获客。{opc['acquisition']}")
    parts.append(f"交付。{opc['delivery']}")
    parts.append(f"变现。{opc['monetization']}")
    if opc.get("reusable"):
        parts.append("可复用经验。" + _join(opc["reusable"]))

    parts.append("五、GitHub 热点项目")
    for idx, repo in enumerate(brief["github"]):
        parts.append(f"{CN_NUM[idx]}，{repo['repo']}。{repo['what']}")
        if repo.get("tech"):
            parts.append(f"技术亮点：{repo['tech']}")
        if repo.get("usecase"):
            parts.append(f"适用场景：{repo['usecase']}")

    parts.append("六、简讯速览")
    for group in brief["quick"]:
        parts.append(f"{group['channel']}。")
        parts.append(_join([entry["text"] for entry in group["items"]]))

    text = "\n".join(p.strip() for p in parts if p and p.strip())
    return text


def _env() -> Environment:
    env = Environment(
        loader=FileSystemLoader(str(TEMPLATES)),
        autoescape=select_autoescape(["html", "xml"]),
        trim_blocks=True,
        lstrip_blocks=True,
    )
    env.filters["fmt_duration"] = fmt_duration
    env.filters["human_time"] = _human_time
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
        return template.render(
            base=base,
            rec=rec,
            brief=rec["brief"],
            is_latest=is_latest,
            nav=_dates_nav(records, rec["date"], base),
            date_text=date_display(rec["date"]),
            weekday=WEEKDAYS[date_cls.fromisoformat(rec["date"]).weekday()],
            duration_text=fmt_duration(rec["audio"]["duration"]),
            audio_url=f"{base}audio/{Path(rec['audio']['url']).name}",
            feed_url=f"{base}feed.xml",
            site_url=CONFIG.site_url,
            generated_at=rec.get("generated_at", ""),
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
            "guid": f"daily-brief-{rec['date']}",
            "pub": pub,
            "desc": desc,
            "audio": f"{site}/audio/{Path(rec['audio']['url']).name}",
            "size": rec["audio"]["size"],
            "duration": fmt_duration(rec["audio"]["duration"]),
        })
    xml = ['<?xml version="1.0" encoding="UTF-8"?>',
           '<rss version="2.0" xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd">',
           "<channel>",
           "<title>每日调查简报</title>",
           f"<link>{escape(site)}/</link>",
           "<language>zh-CN</language>",
           "<description>每日 6:00 自动生成的调查简报：AI、国际经济、宏观大势、一人公司、GitHub 热点与简讯速览。</description>",
           "<itunes:author>每日调查简报</itunes:author>",
           "<itunes:category text=\"News\"/>",
           "<itunes:explicit>false</itunes:explicit>",
           f'<itunes:image href="{escape(site)}/icons/icon-512.png"/>',
           f"<image><url>{escape(site)}/icons/icon-512.png</url><title>每日调查简报</title><link>{escape(site)}/</link></image>"]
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
    from datetime import datetime, timedelta, timezone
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
        "audio": f"audio/{Path(rec['audio']['url']).name}",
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

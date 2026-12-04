# -*- coding: utf-8 -*-
"""总编排：采集 → 去重 → 生成 → 渲染 → 合成 → 打包。"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from . import fetch, llm, render, tts
from .config import ARCHIVE, AUDIO, CONFIG, DATA, DOCS, ROOT

CST = timezone(timedelta(hours=8))
FIXTURE = ROOT / "tests" / "fixture.json"


def log(message: str) -> None:
    print(message, flush=True)


def load_records() -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for path in DATA.glob("brief-*.json"):
        try:
            records.append(json.loads(path.read_text(encoding="utf-8")))
        except Exception as exc:  # noqa: BLE001
            log(f"  ! 跳过损坏的记录 {path.name}: {exc}")
    records.sort(key=lambda r: r["date"], reverse=True)
    return records


def build_history(records: list[dict[str, Any]], days: int = 14) -> str:
    lines: list[str] = []
    for rec in records[:days]:
        brief = rec["brief"]
        titles = "；".join(f["title"] for f in brief["features"])
        repos = "、".join(g["repo"] for g in brief["github"])
        lines.append(f"- {rec['date']}：{titles}；案例：{brief['opc']['name']}；GitHub：{repos}")
    return "\n".join(lines)


def history_keys(records: list[dict[str, Any]], days: int = 14) -> tuple[set[str], set[str]]:
    urls: set[str] = set()
    keys: set[str] = set()
    for rec in records[:days]:
        brief = rec["brief"]
        for feat in brief["features"]:
            urls.update(s["url"] for s in feat.get("sources", []))
            keys.add(fetch.title_key(feat["title"]))
        for group in brief["quick"]:
            for entry in group["items"]:
                urls.update(s["url"] for s in entry.get("sources", []))
        urls.update(s["url"] for s in brief["opc"].get("sources", []))
    return urls, keys


def filter_history(items: list[fetch.Item], urls: set[str], keys: set[str]) -> list[fetch.Item]:
    kept = []
    for item in items:
        if item.url in urls:
            continue
        if fetch.title_key(item.title) in keys:
            continue
        kept.append(item)
    return kept


def write_record(record: dict[str, Any]) -> Path:
    path = DATA / f"brief-{record['date']}.json"
    path.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def prune(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    cutoff = (datetime.now(CST) - timedelta(days=CONFIG.keep_days)).date()
    kept = [r for r in records if datetime.fromisoformat(r["date"]).date() >= cutoff]
    for rec in records:
        if rec in kept:
            continue
        for path in (DATA / f"brief-{rec['date']}.json", ARCHIVE / f"{rec['date']}.html",
                     AUDIO / f"brief-{rec['date']}.mp3"):
            if path.exists():
                path.unlink()
                log(f"  清理过期文件 {path.name}")
    return kept


def clean_orphan_audio(records: list[dict[str, Any]]) -> None:
    referenced = {Path(r["audio"]["url"]).name for r in records if r.get("audio")}
    for mp3 in AUDIO.glob("*.mp3"):
        if mp3.name not in referenced:
            mp3.unlink()
            log(f"  清理无引用音频 {mp3.name}")


async def run(args: argparse.Namespace) -> int:
    today = datetime.now(CST)
    date_str = args.date or today.strftime("%Y-%m-%d")
    datetime.fromisoformat(date_str)

    DATA.mkdir(parents=True, exist_ok=True)
    AUDIO.mkdir(parents=True, exist_ok=True)

    existing = load_records()
    if not args.force and any(r["date"] == date_str for r in existing):
        if args.skip_if_exists:
            log(f"今日（{date_str}）已生成，跳过。")
            return 0
        log(f"  ! {date_str} 已存在，使用 --force 可覆盖")

    log(f"===== 每日调查简报 {date_str} =====")

    if args.fixture:
        if not FIXTURE.exists():
            log(f"缺少样例文件 {FIXTURE}")
            return 1
        brief = json.loads(FIXTURE.read_text(encoding="utf-8"))
        stats = {"mode": "fixture", "candidates": 0}
        log("[1/6] 样例模式，跳过采集与大模型")
    else:
        log("[1/6] 采集多源素材…")
        bundle = await fetch.collect()
        all_items = fetch.dedupe_and_filter(bundle.items + bundle.youtube)
        urls, keys = history_keys(existing)
        all_items = filter_history(all_items, urls, keys)
        picked = fetch.assign_ids(all_items, CONFIG.max_candidates + 8)
        candidates = [i for i in picked if i.channel != "youtube"]
        youtube = [i for i in picked if i.channel == "youtube"]
        stats = fetch.summarize_bundle(bundle, candidates)
        log(f"      候选 {len(candidates)} 条，GitHub {len(bundle.github)} 个，"
            f"X 趋势 {len(bundle.x_trends)} 条，失败源 {len(bundle.failures)} 个")
        if len(candidates) < 20:
            log("  ! 候选素材过少，检查网络或 RSS 源可用性")
            return 1

        log("[2/6] 大模型生成六模块…")
        brief, usage = llm.generate(date_str, candidates, bundle.github, bundle.x_trends,
                                    youtube, build_history(existing))
        stats["usage"] = usage
        stats["attempts"] = brief.get("_attempts")
        if brief.get("_forbidden_hits"):
            log(f"      已剔除口头禅：{'、'.join(brief['_forbidden_hits'])}")

    brief["date"] = date_str

    log("[3/6] 生成播音稿并合成语音…")
    tts_text = render.build_tts_text({"date": date_str, "brief": brief})
    audio_path = AUDIO / f"brief-{date_str}.mp3"
    if args.no_tts and audio_path.exists():
        from mutagen.mp3 import MP3
        audio = MP3(audio_path)
        audio_info = {"duration": round(float(audio.info.length), 1),
                      "size": audio_path.stat().st_size, "chars": len(tts_text)}
        log("      --no-tts：复用已有音频")
    else:
        audio_info = await tts.synthesize(tts_text, audio_path, CONFIG.voice, CONFIG.rate)
    log(f"      音频 {render.fmt_duration(audio_info['duration'])}，"
        f"{audio_info['size'] / 1024 / 1024:.1f} MB，播音稿 {audio_info['chars']} 字")

    record = {
        "date": date_str,
        "generated_at": today.replace(microsecond=0).isoformat(),
        "brief": brief,
        "audio": {
            "url": f"audio/brief-{date_str}.mp3",
            "duration": audio_info["duration"],
            "size": audio_info["size"],
            "chars": audio_info["chars"],
        },
        "stats": stats,
    }
    write_record(record)

    log("[4/6] 渲染静态页面与 RSS…")
    records = prune(load_records())
    render.copy_web_assets()
    render.render_site(records)
    (DOCS / "feed.xml").write_text(render.render_feed(records), encoding="utf-8")
    (DATA / "index.json").write_text(render.render_index_json(records), encoding="utf-8")
    clean_orphan_audio(records)

    log("[5/6] 自检…")
    checks = {
        "首页": (DOCS / "index.html").exists(),
        "RSS": (DOCS / "feed.xml").exists(),
        "音频": audio_path.exists(),
        "历史页": (ARCHIVE / f"{date_str}.html").exists(),
        "图标": (DOCS / "icons" / "icon-512.png").exists(),
    }
    for name, ok in checks.items():
        log(f"      {'✓' if ok else '✗'} {name}")
    if not CONFIG.site_url:
        log("  ! SITE_URL 为空：RSS 中音频为相对地址，部分播客客户端无法播放")

    log("[6/6] 完成。")
    log(f"      页面：{DOCS / 'index.html'}")
    log(f"      期数：{len(records)} 期，保留 {CONFIG.keep_days} 天")
    return 0 if all(checks.values()) else 1


def main() -> None:
    parser = argparse.ArgumentParser(description="生成每日调查简报")
    parser.add_argument("--date", help="指定日期 YYYY-MM-DD，默认今天（北京时间）")
    parser.add_argument("--fixture", action="store_true", help="使用本地样例数据，跳过采集与模型")
    parser.add_argument("--force", action="store_true", help="同日已存在时覆盖")
    parser.add_argument("--skip-if-exists", action="store_true", help="同日已存在时直接退出（定时任务用）")
    parser.add_argument("--no-tts", action="store_true", help="复用已有音频，仅重渲染")
    args = parser.parse_args()
    try:
        sys.exit(asyncio.run(run(args)))
    except llm.BriefError as exc:
        log(f"生成失败：{exc}")
        sys.exit(2)


if __name__ == "__main__":
    main()

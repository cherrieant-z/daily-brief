# -*- coding: utf-8 -*-
"""总编排：采集 → 去重 → 两段生成 → 渲染 → 合成 → 发布。

三种运行模式：
- 默认（06:00 / 06:40）：完整生成六模块；
- --incremental（07:30）：只重写宏观模块，补国内晨间要闻，其余保持不变；
- --fixture：用本地样例数据跑通渲染与语音链路，不花钱。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from . import fetch, llm, publish, render, tts
from .config import ARCHIVE, AUDIO, CONFIG, DATA, DOCS, ROOT

CST = timezone(timedelta(hours=8))
FIXTURE = ROOT / "tests" / "fixture.json"


def log(message: str) -> None:
    print(message, flush=True)


# ---------------------------------------------------------------- 记录读写

def load_records() -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for path in DATA.glob("brief-*.json"):
        try:
            rec = json.loads(path.read_text(encoding="utf-8"))
            rec["brief"] = render.upgrade_brief(rec["brief"])
            records.append(rec)
        except Exception as exc:  # noqa: BLE001
            log(f"  ! 跳过损坏的记录 {path.name}: {exc}")
    records.sort(key=lambda r: r["date"], reverse=True)
    return records


def write_record(record: dict[str, Any]) -> Path:
    path = DATA / f"brief-{record['date']}.json"
    path.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


# ---------------------------------------------------------------- 历史叙述

def build_history(records: list[dict[str, Any]], days: int = 14) -> tuple[str, list[str]]:
    """返回（提示词用的已播叙述，用于重复检测的原文）。"""
    records = [r for r in records if not r.get("sample")]
    lines: list[str] = []
    texts: list[str] = []
    for rec in records[:days]:
        brief = rec["brief"]
        for feat in brief["features"]:
            narration = "".join(render.bullet_text(b) for b in feat["evolution"] + feat["context"])
            lines.append(f"- {rec['date']}｜{feat['field']}｜{feat['title']}｜已播：{narration[:130]}")
            texts.append(feat["title"] + narration)
        opc = brief["opc"]
        lines.append(f"- {rec['date']}｜案例｜{opc['name']}｜{opc.get('one_liner', '')[:60]}")
        texts.append(f"{opc['name']}{opc.get('one_liner', '')}")
        repos = "、".join(g["repo"] for g in brief.get("github") or [])
        if repos:
            lines.append(f"- {rec['date']}｜GitHub｜{repos}")
        titles = "；".join(b["title"] for b in brief["macro"].get("briefs") or [])
        if titles:
            lines.append(f"- {rec['date']}｜宏观要闻｜{titles[:160]}")
            texts.append(titles)
    return "\n".join(lines), texts


def history_urls(records: list[dict[str, Any]], days: int = 14) -> set[str]:
    """只排除"同一篇文章"，不排除"同一事件"——事件允许跟进，叙述才需要去重。"""
    urls: set[str] = set()
    for rec in [r for r in records if not r.get("sample")][:days]:
        brief = rec["brief"]
        for feat in brief["features"]:
            urls.update(s["url"] for s in feat.get("sources", []))
        for b in brief["macro"].get("briefs") or []:
            urls.update(s["url"] for s in b.get("sources", []))
        for group in brief["quick"]:
            for entry in group["items"]:
                urls.update(s["url"] for s in entry.get("sources", []))
        urls.update(s["url"] for s in brief["opc"].get("sources", []))
    return urls


# ---------------------------------------------------------------- 清理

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


# ---------------------------------------------------------------- 音频

async def produce_audio(date_str: str, brief: dict[str, Any], args: argparse.Namespace) -> dict[str, Any]:
    tts_text = render.build_tts_text({"date": date_str, "brief": brief})
    audio_path = AUDIO / f"brief-{date_str}.mp3"
    AUDIO.mkdir(parents=True, exist_ok=True)

    if args.no_tts and audio_path.exists():
        from mutagen.mp3 import MP3
        audio = MP3(audio_path)
        info = {"duration": round(float(audio.info.length), 1),
                "size": audio_path.stat().st_size, "chars": len(tts_text)}
        log("      --no-tts：复用已有音频")
    else:
        info = await tts.synthesize(tts_text, audio_path, CONFIG.voice, CONFIG.rate)

    # 播放地址一律用相对路径，由 Pages 分发（github.io 国内可达）；
    # Release 仅作 Actions 内部持久备份，绝不写进页面，否则手机拉不到会点不动。
    url = f"audio/{audio_path.name}"
    if not args.fixture and not args.no_upload:
        published = await publish.upload(audio_path, audio_path.name)
        if published:
            log(f"      已备份 Release：{audio_path.name}")
        elif publish.enabled():
            log("  ! Release 备份失败，音频仅随 Pages 部署")
        else:
            log("  ! 未配置 GH_TOKEN，音频仅随本地 Pages 部署")
    return {"url": url, "duration": info["duration"], "size": info["size"], "chars": info["chars"]}


# ---------------------------------------------------------------- 渲染

async def render_all() -> list[dict[str, Any]]:
    records = prune(load_records())
    # Pages 只部署工作区里真实存在的文件，而 mp3 不入 git，
    # 干净的 checkout 里 docs/audio 是空的，必须先从 Release 回填历史音频，
    # 否则除当天之外的历史期数全部 404。
    wanted = {Path(r["audio"]["url"]).name for r in records if r.get("audio")}
    try:
        fetched = await publish.download_missing(AUDIO, wanted)
        if fetched:
            log(f"  从 Release 回填音频 {len(fetched)} 个：{'、'.join(fetched)}")
    except Exception as exc:  # noqa: BLE001
        log(f"  ! 回填历史音频失败：{type(exc).__name__} {exc}")
    render.copy_web_assets()
    render.render_site(records)
    (DOCS / "feed.xml").write_text(render.render_feed(records), encoding="utf-8")
    (DATA / "index.json").write_text(render.render_index_json(records), encoding="utf-8")
    clean_orphan_audio(records)
    return records


# ---------------------------------------------------------------- 主流程

async def run_full(date_str: str, existing: list[dict[str, Any]], args: argparse.Namespace) -> int:
    if args.fixture:
        if not FIXTURE.exists():
            log(f"缺少样例文件 {FIXTURE}")
            return 1
        brief = render.upgrade_brief(json.loads(FIXTURE.read_text(encoding="utf-8")))
        stats: dict[str, Any] = {"mode": "fixture", "candidates": 0}
        log("[2/6] 样例模式，跳过采集与大模型")
    else:
        log("[1/6] 采集多源素材…")
        bundle = await fetch.collect()
        # 排除当天旧版本：同一天重跑时不能把自己的上一版当成"已播过"，否则素材会越跑越少
        prev = [r for r in existing if r["date"] != date_str]
        urls = history_urls(prev)
        fresh = [i for i in bundle.items if i.url not in urls]
        picked = fetch.assign_ids(fresh, CONFIG.max_candidates + 10)
        candidates = [i for i in picked if i.channel != "youtube"]
        youtube = [i for i in picked if i.channel == "youtube"] or bundle.youtube
        stats = fetch.summarize_bundle(bundle, candidates)
        stats["dropped_seen"] = len(bundle.items) - len(fresh)
        log(f"      候选 {len(candidates)} 条（排除已播 {stats['dropped_seen']} 条），"
            f"GitHub {len(bundle.github)} 个，X 趋势 {len(bundle.x_trends)} 条，"
            f"失败源 {len(bundle.failures)} 个")
        if bundle.failures:
            log(f"      失败源：{'、'.join(bundle.failures[:6])}")
        for note in bundle.notes:
            log(f"      · {note}")
        if len(candidates) < 20:
            log("  ! 候选素材过少，检查网络或 RSS 源可用性")
            return 1

        log("[2/6] 大模型生成（两段调用）…")
        history_prompt, history_texts = build_history(prev)
        brief, usage = llm.generate(date_str, candidates, bundle.github, bundle.x_trends,
                                    youtube, history_prompt, history_texts)
        stats["usage"] = usage
        stats["attempts"] = brief.get("_attempts")
        stats["overlap"] = brief.get("_overlap")
        log(f"      token 用量：输入 {usage.get('prompt_tokens', 0)} / "
            f"输出 {usage.get('completion_tokens', 0)}，历史重合率 {brief.get('_overlap', 0):.0%}")
        for feat in brief["features"]:
            mark = "主打" if feat["tier"] == "main" else "次要"
            log(f"      [{mark}] {feat['field']}：{feat['title']}")

    brief["date"] = date_str
    if not brief.get("tier_note"):
        secondary = [f for f in brief["features"] if f.get("tier") == "secondary"]
        brief["tier_note"] = secondary[0].get("downgrade_note", "") if secondary else ""

    log("[3/6] 生成播音稿并合成语音…")
    audio_info = await produce_audio(date_str, brief, args)
    log(f"      音频 {render.fmt_duration(audio_info['duration'])}，"
        f"{audio_info['size'] / 1024 / 1024:.1f} MB，播音稿 {audio_info['chars']} 字")

    record = {
        "date": date_str,
        "generated_at": datetime.now(CST).replace(microsecond=0).isoformat(),
        "brief": brief,
        "audio": audio_info,
        "stats": stats,
    }
    if args.fixture:
        record["sample"] = True
    write_record(record)

    log("[4/6] 渲染静态页面与 RSS…")
    records = await render_all()

    log("[5/6] 自检…")
    checks = {
        "首页": (DOCS / "index.html").exists(),
        "RSS": (DOCS / "feed.xml").exists(),
        "音频": (AUDIO / f"brief-{date_str}.mp3").exists(),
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


async def run_incremental(date_str: str, existing: list[dict[str, Any]], args: argparse.Namespace) -> int:
    record = next((r for r in existing if r["date"] == date_str), None)
    if not record:
        log(f"  ! 今日（{date_str}）尚无 06:00 版本，改为完整生成")
        return await run_full(date_str, existing, args)
    if record.get("refreshed_at") and not args.force:
        log(f"今日（{date_str}）已在 {record['refreshed_at']} 完成晨间增量，跳过。")
        return 0

    log(f"===== 晨间增量刷新 {date_str} =====")
    log("[1/4] 抓取晨间新增素材…")
    bundle = await fetch.collect()
    seen = history_urls([r for r in existing if r["date"] != date_str])
    fresh = [i for i in bundle.items if i.url not in seen]
    picked = fetch.assign_ids(fresh, CONFIG.max_candidates)
    log(f"      新增候选 {len(picked)} 条，失败源 {len(bundle.failures)} 个")
    if len(picked) < 10:
        log("  ! 新增素材过少，保留 06:00 版本不变")
        return 0

    log("[2/4] 重写宏观模块…")
    history_prompt, _ = build_history([r for r in existing if r["date"] != date_str])
    macro, usage = llm.refresh_macro(date_str, picked, record["brief"]["macro"], history_prompt)
    record["brief"]["macro"] = macro
    record["refreshed_at"] = datetime.now(CST).replace(microsecond=0).isoformat()
    record["refresh_usage"] = usage
    log(f"      趋势 {len(macro['trends'])} 条，要闻 {len(macro['briefs'])} 条")

    log("[3/4] 重新合成语音…")
    record["audio"] = await produce_audio(date_str, record["brief"], args)
    log(f"      音频 {render.fmt_duration(record['audio']['duration'])}，"
        f"{record['audio']['size'] / 1024 / 1024:.1f} MB")
    write_record(record)

    log("[4/4] 重新渲染…")
    records = await render_all()
    log(f"      完成，共 {len(records)} 期")
    return 0


async def run_rerender(date_str: str, existing: list[dict[str, Any]], args: argparse.Namespace) -> int:
    """只重跑语音与渲染，不重新采集、不调用模型。

    改播音清洗规则、页面样式或模板后用它，省掉一次模型费用。
    """
    rec = next((r for r in existing if r["date"] == date_str), None)
    if not rec:
        log(f"  ! 找不到 {date_str} 的已有记录，无法重渲染")
        return 1

    log(f"===== 重渲染 {date_str}（不调用模型）=====")
    log("[1/3] 重新生成播音稿并合成语音…")
    audio_info = await produce_audio(date_str, rec["brief"], args)
    log(f"      音频 {render.fmt_duration(audio_info['duration'])}，"
        f"{audio_info['size'] / 1024 / 1024:.1f} MB，播音稿 {audio_info['chars']} 字")

    rec["audio"] = audio_info
    rec["generated_at"] = datetime.now(CST).replace(microsecond=0).isoformat()
    write_record(rec)

    log("[2/3] 渲染静态页面与 RSS…")
    records = await render_all()

    log("[3/3] 完成。")
    log(f"      页面：{DOCS / 'index.html'}")
    log(f"      期数：{len(records)} 期，保留 {CONFIG.keep_days} 天")
    return 0


async def run(args: argparse.Namespace) -> int:
    today = datetime.now(CST)
    date_str = args.date or today.strftime("%Y-%m-%d")
    datetime.fromisoformat(date_str)

    DATA.mkdir(parents=True, exist_ok=True)
    AUDIO.mkdir(parents=True, exist_ok=True)

    existing = load_records()
    if not args.incremental and not args.force and any(r["date"] == date_str for r in existing):
        if args.skip_if_exists:
            log(f"今日（{date_str}）已生成，跳过。")
            return 0
        log(f"  ! {date_str} 已存在，使用 --force 可覆盖")

    if args.incremental:
        return await run_incremental(date_str, existing, args)
    if args.rerender:
        return await run_rerender(date_str, existing, args)

    log(f"===== 每日早间情报简报 {date_str} =====")
    return await run_full(date_str, existing, args)


def main() -> None:
    parser = argparse.ArgumentParser(description="生成每日早间情报简报")
    parser.add_argument("--date", help="指定日期 YYYY-MM-DD，默认今天（北京时间）")
    parser.add_argument("--fixture", action="store_true", help="使用本地样例数据，跳过采集与模型")
    parser.add_argument("--incremental", action="store_true", help="仅刷新宏观模块（07:30 晨间增量）")
    parser.add_argument("--force", action="store_true", help="同日已存在时覆盖")
    parser.add_argument("--skip-if-exists", action="store_true", help="同日已存在时直接退出（定时任务用）")
    parser.add_argument("--no-tts", action="store_true", help="复用已有音频，仅重渲染")
    parser.add_argument("--rerender", action="store_true",
                        help="读取已有内容，仅重跑语音与渲染（不采集、不调模型）")
    parser.add_argument("--no-upload", action="store_true", help="不传 Release，音频留本地")
    args = parser.parse_args()
    try:
        sys.exit(asyncio.run(run(args)))
    except llm.BriefError as exc:
        log(f"生成失败：{exc}")
        sys.exit(2)


if __name__ == "__main__":
    main()

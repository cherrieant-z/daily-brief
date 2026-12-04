# -*- coding: utf-8 -*-
"""大模型生成层：两段式调用 + 强校验 + 来源回填 + 截断与重复检测。

为什么要两段：
- 六模块一次写完约 3500-4500 字，逼近单次输出上限，一旦截断整份 JSON 作废；
- 拆成「金句+主打」「宏观+OPC+GitHub+简讯」两段，各自留足输出预算，
  并且可以只重跑失败的那一段，省时省钱。

关键约束：模型只能返回素材编号（source_ids），真实 URL 由本地映射回填，
从结构上杜绝"看起来很像"的编造链接。
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import httpx

from .config import CONFIG
from .fetch import GitHubProject, Item

PROMPT_DIR = Path(__file__).resolve().parent / "prompts"

FORBIDDEN_PHRASES = [
    "小伙伴们", "大家好", "欢迎收听", "简单来说", "换句话说", "说白了",
    "让我们一起", "我们来看看", "今天聊聊", "干货", "小白", "一文读懂",
    "划重点", "总之", "总的来说", "话说回来", "值得注意的是", "不难发现",
    "众所周知", "首先我们",
]

QUICK_CHANNELS = ["OPC / 工业互联", "YouTube", "X", "TikTok"]
JUDGMENT_LABEL = "【本刊判断】"


class BriefError(RuntimeError):
    pass


# ---------------------------------------------------------------- 文本清洗

def _clean_field(text: Any) -> str:
    if not isinstance(text, str):
        return ""
    text = text.replace("**", "").replace("##", "").replace("`", "")
    text = re.sub(r"^\s*[-*•]\s+", "", text, flags=re.MULTILINE)
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"[ \t]+", " ", text)
    text = text.replace(JUDGMENT_LABEL, "")
    return text.strip()


def _strip_forbidden(text: str) -> tuple[str, list[str]]:
    hits: list[str] = []
    for phrase in FORBIDDEN_PHRASES:
        if phrase in text:
            hits.append(phrase)
            text = text.replace(phrase + "，", "").replace(phrase + "：", "")
            text = text.replace(phrase, "")
    text = re.sub(r"([，。；：])\1+", r"\1", text)
    text = re.sub(r"^[，。；：]+", "", text)
    return text.strip(), hits


def _count(text: str) -> int:
    return len(re.sub(r"\s", "", text or ""))


# ---------------------------------------------------------------- 提示词拼装

def _read_prompt(name: str) -> str:
    path = PROMPT_DIR / name
    if not path.exists():
        raise BriefError(f"缺少提示词文件 {path}")
    return path.read_text(encoding="utf-8")


def _build_candidates(items: list[Item]) -> str:
    return "\n".join(item.to_prompt_line() for item in items)


def _build_github(projects: list[GitHubProject]) -> str:
    if not projects:
        return "（今日未抓取到 GitHub Trending，请将 github 字段写为空数组）"
    return "\n".join(
        f"{p.repo} | +{p.stars_today} stars today | {p.language or '未标注'} | "
        f"{p.description[:120]} | {p.url}"
        for p in projects
    )


def _build_youtube(items: list[Item]) -> str:
    if not items:
        return "（未抓取到，简讯 YouTube 频道写「今日无可核实热点」）"
    return "\n".join(f"[{i.sid}] {i.title} | {i.source} | {i.url}" for i in items)


def _fill(template: str, mapping: dict[str, str]) -> str:
    for key, value in mapping.items():
        template = template.replace("{{" + key + "}}", value)
    return template


def _messages(prompt: str) -> list[dict[str, str]]:
    return [
        {"role": "system",
         "content": "你是严谨的中文情报简报主编，只输出合法 JSON，不输出任何解释、不加代码块。"},
        {"role": "user", "content": prompt},
    ]


# ---------------------------------------------------------------- 调用

def call_llm(messages: list[dict[str, str]], *, max_tokens: int = 6000,
             temperature: float = 0.55) -> tuple[str, dict[str, Any], str]:
    if not CONFIG.llm_api_key:
        raise BriefError("缺少 LLM_API_KEY，请在 .env 或 GitHub Secrets 中配置")
    url = f"{CONFIG.llm_base_url}/chat/completions"
    payload = {
        "model": CONFIG.llm_model,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "response_format": {"type": "json_object"},
    }
    headers = {"Authorization": f"Bearer {CONFIG.llm_api_key}", "Content-Type": "application/json"}
    with httpx.Client(timeout=600) as client:
        resp = client.post(url, json=payload, headers=headers)
    if resp.status_code >= 400:
        raise BriefError(f"LLM 请求失败 {resp.status_code}: {resp.text[:400]}")
    data = resp.json()
    choice = (data.get("choices") or [{}])[0]
    content = (choice.get("message") or {}).get("content") or ""
    finish = str(choice.get("finish_reason") or "")
    if finish == "length":
        raise BriefError("输出被截断（finish_reason=length），需要精简篇幅后重试")
    return content, data.get("usage", {}), finish


def parse_json(content: str) -> dict[str, Any]:
    text = (content or "").strip()
    text = re.sub(r"^```(?:json)?\s*", "", text)
    text = re.sub(r"\s*```$", "", text)
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end == -1:
        raise BriefError("模型未返回 JSON")
    if not text.rstrip().endswith("}"):
        raise BriefError("JSON 不完整，疑似输出被截断")
    return json.loads(text[start:end + 1])


# ---------------------------------------------------------------- 归一化

def _ids(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(v).strip() for v in value if str(v).strip()]


def _bullets(value: Any, default_kind: str = "fact") -> list[dict[str, Any]]:
    """把字符串或对象统一成 {text, kind, source_ids}。

    没有来源的 bullet 一律视为判断（judgment）——宁可按判断标注，
    也不给分析硬挂一个来源。
    """
    out: list[dict[str, Any]] = []
    if not isinstance(value, list):
        return out
    for raw in value:
        if isinstance(raw, str):
            text = _clean_field(raw)
            kind, ids = ("judgment" if default_kind == "judgment" else "fact"), []
        elif isinstance(raw, dict):
            text = _clean_field(raw.get("text") or raw.get("content") or "")
            ids = _ids(raw.get("source_ids"))
            declared = str(raw.get("kind", "")).strip().lower()
            if declared.startswith("judg") or declared in {"判断", "分析", "opinion"}:
                kind = "judgment"
            elif declared.startswith("fact") or declared in {"事实", "news"}:
                kind = "fact"
            else:
                kind = "fact" if ids else "judgment"
        else:
            continue
        if not text:
            continue
        if kind == "fact" and not ids:
            kind = "judgment"
        if kind == "judgment":
            ids = []
        out.append({"text": text, "kind": kind, "source_ids": ids})
    return out


def _normalize_feature(raw: dict[str, Any], clean) -> dict[str, Any]:
    field = str(raw.get("field", "")).strip()
    if "人工智能" in field or field.upper() == "AI":
        field = "AI"
    elif "经济" in field:
        field = "国际经济"
    tier = str(raw.get("tier", "main")).strip().lower()
    tier = "secondary" if tier.startswith("second") or tier in {"次要", "备选"} else "main"
    return {
        "field": field,
        "tier": tier,
        "title": clean(raw.get("title")),
        "dek": clean(raw.get("dek")),
        "evolution": _bullets(raw.get("evolution"), "fact"),
        "context": _bullets(raw.get("context"), "fact"),
        "downgrade_note": clean(raw.get("downgrade_note")),
        "source_ids": [],
    }


def _normalize_macro(raw: dict[str, Any], clean) -> dict[str, Any]:
    macro = raw or {}
    return {
        "summary": clean(macro.get("summary")),
        "trends": [
            {"label": clean(t.get("label")), "text": clean(t.get("text"))}
            for t in (macro.get("trends") or []) if isinstance(t, dict)
        ],
        "briefs": [
            {"title": clean(b.get("title")), "text": clean(b.get("text")),
             "source_ids": _ids(b.get("source_ids"))}
            for b in (macro.get("briefs") or []) if isinstance(b, dict)
        ],
    }


def normalize_a(data: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    hits: list[str] = []

    def clean(value: Any) -> str:
        text, h = _strip_forbidden(_clean_field(value))
        hits.extend(h)
        return text

    quote = data.get("quote") or {}
    brief = {
        "quote": {"text": clean(quote.get("text")), "note": clean(quote.get("note"))},
        "features": [_normalize_feature(f, clean)
                     for f in (data.get("features") or []) if isinstance(f, dict)],
    }
    return brief, sorted(set(hits))


def normalize_b(data: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    hits: list[str] = []

    def clean(value: Any) -> str:
        text, h = _strip_forbidden(_clean_field(value))
        hits.extend(h)
        return text

    brief = {"macro": _normalize_macro(data.get("macro") or {}, clean)}

    opc = data.get("opc") or {}
    brief["opc"] = {
        "name": clean(opc.get("name")),
        "one_liner": clean(opc.get("one_liner")),
        "acquisition": clean(opc.get("acquisition")),
        "delivery": clean(opc.get("delivery")),
        "monetization": clean(opc.get("monetization")),
        "reusable": [clean(x) for x in (opc.get("reusable") or []) if isinstance(x, str) and clean(x)],
        "source_ids": _ids(opc.get("source_ids")),
    }

    gh = []
    for item in data.get("github") or []:
        if not isinstance(item, dict):
            continue
        gh.append({
            "repo": str(item.get("repo", "")).strip().replace(" ", ""),
            "url": str(item.get("url", "")).strip(),
            "what": clean(item.get("what")),
            "tech": clean(item.get("tech")),
            "usecase": clean(item.get("usecase")),
        })
    brief["github"] = gh

    quick: dict[str, dict[str, Any]] = {}
    for group in data.get("quick") or []:
        if not isinstance(group, dict):
            continue
        channel = str(group.get("channel", "")).strip()
        if "OPC" in channel or "工业" in channel:
            channel = "OPC / 工业互联"
        elif "YouTube" in channel or "油管" in channel:
            channel = "YouTube"
        elif channel.upper() == "X" or "推特" in channel:
            channel = "X"
        elif "TikTok" in channel:
            channel = "TikTok"
        if not channel:
            continue
        # 模型偶尔把同一频道拆成两组，这里按频道合并，避免页面上出现重复栏目
        slot = quick.setdefault(channel, {"channel": channel, "items": [], "empty_note": ""})
        for item in group.get("items") or []:
            if not isinstance(item, dict):
                continue
            text = clean(item.get("text"))
            if not text:
                continue
            slot["items"].append({"text": text, "source_ids": _ids(item.get("source_ids"))})
        note = clean(group.get("empty_note"))
        if note and not slot["empty_note"]:
            slot["empty_note"] = note
    # 有内容就不该再挂「无可核实热点」的空状态，否则页面上自相矛盾
    for slot in quick.values():
        if slot["items"]:
            slot["empty_note"] = ""
    brief["quick"] = list(quick.values())
    return brief, sorted(set(hits))


def normalize_macro_only(data: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    hits: list[str] = []

    def clean(value: Any) -> str:
        text, h = _strip_forbidden(_clean_field(value))
        hits.extend(h)
        return text

    return {"macro": _normalize_macro(data.get("macro") or {}, clean)}, sorted(set(hits))


# ---------------------------------------------------------------- 校验

def _check_ids(ids: list[str], by_sid: dict[str, Item], where: str, errors: list[str]) -> None:
    for sid in ids:
        if sid not in by_sid:
            errors.append(f"{where}: 未知来源编号 {sid}")


def validate_a(brief: dict[str, Any], by_sid: dict[str, Item]) -> list[str]:
    errors: list[str] = []
    quote = brief.get("quote") or {}
    if _count(quote.get("text", "")) < 8:
        errors.append("quote.text 过短或为空")
    if _count(quote.get("note", "")) < 10:
        errors.append("quote.note 过短")

    features = brief.get("features") or []
    if len(features) != 2:
        errors.append(f"features 必须为 2 篇，当前 {len(features)} 篇")
        return errors

    fields = {f.get("field") for f in features}
    if not {"AI", "国际经济"} <= fields:
        errors.append(f"features 必须覆盖 AI 与 国际经济，当前 {fields}")
    if features[0].get("tier") != "main":
        errors.append("第一篇 tier 必须为 main")

    for feat in features:
        name = feat.get("title") or feat.get("field")
        tier = feat.get("tier") or "main"
        if not feat.get("title"):
            errors.append(f"{name}: 缺少 title")
        if tier == "secondary" and not feat.get("downgrade_note"):
            errors.append(f"{name}: 降级篇必须写 downgrade_note")

        evo, ctx = feat.get("evolution") or [], feat.get("context") or []
        if len(evo) < 3:
            errors.append(f"{name}: evolution 少于 3 条")
        if len(ctx) < 2:
            errors.append(f"{name}: context 少于 2 条")
        for idx, bullet in enumerate(evo + ctx, start=1):
            if bullet["kind"] == "fact" and not bullet["source_ids"]:
                errors.append(f"{name}: 第 {idx} 条事实缺少 source_ids")
            _check_ids(bullet["source_ids"], by_sid, name, errors)
        if not any(b["kind"] == "fact" for b in evo + ctx):
            errors.append(f"{name}: 全是判断句，缺少可核实事实")

        total = _count(feat.get("dek", "")) + sum(_count(b["text"]) for b in evo + ctx)
        # 提示词要求 main≥550 / secondary≥400，校验留 90 字缓冲：
        # 模型对中文字数的自我估算偏差通常在 10% 上下，卡在提示词下限会反复误杀。
        floor = 330 if tier == "secondary" else 460
        if total < floor:
            errors.append(f"{name}: 正文仅 {total} 字，低于 {floor} 字下限")
        if _count(feat.get("downgrade_note", "")) > 40:
            errors.append(f"{name}: downgrade_note 过长")
    return errors


def validate_b(brief: dict[str, Any], by_sid: dict[str, Item],
               github: list[GitHubProject]) -> list[str]:
    errors: list[str] = []
    macro = brief.get("macro") or {}
    if _count(macro.get("summary", "")) < 100:
        errors.append("macro.summary 少于 100 字")
    if len(macro.get("trends") or []) < 2:
        errors.append("macro.trends 少于 2 条")
    if len(macro.get("briefs") or []) < 3:
        errors.append("macro.briefs 少于 3 条")
    for b in macro.get("briefs") or []:
        if not b.get("source_ids"):
            errors.append(f"macro.briefs「{b.get('title')}」缺少 source_ids")
        _check_ids(b.get("source_ids") or [], by_sid, "macro.briefs", errors)

    opc = brief.get("opc") or {}
    placeholder = "无可核实" in (opc.get("name") or "")
    if not placeholder:
        for key in ("name", "acquisition", "delivery", "monetization"):
            need = 2 if key == "name" else 50
            if _count(opc.get(key, "")) < need:
                errors.append(f"opc.{key} 内容不足")
        if len(opc.get("reusable") or []) < 2:
            errors.append("opc.reusable 少于 2 条")
        if not opc.get("source_ids"):
            errors.append("opc 缺少 source_ids")
        _check_ids(opc.get("source_ids") or [], by_sid, "opc", errors)

    known = {p.repo.lower(): p.url for p in github}
    gh = brief.get("github") or []
    if github and not 2 <= len(gh) <= 3:
        errors.append(f"github 需 2-3 个项目，当前 {len(gh)}")
    for item in gh:
        repo = (item.get("repo") or "").lower()
        url = item.get("url") or ""
        if not url.startswith("https://github.com/"):
            errors.append(f"github「{item.get('repo')}」url 非法")
        elif known and url.rstrip("/").lower() != known.get(repo, "").rstrip("/").lower():
            errors.append(f"github「{item.get('repo')}」url 与 Trending 数据不一致")
        if not item.get("what"):
            errors.append(f"github「{item.get('repo')}」缺少 what")

    channels = [g.get("channel") for g in brief.get("quick") or []]
    for expected in QUICK_CHANNELS:
        if expected not in channels:
            errors.append(f"quick 缺少频道 {expected}")
    for group in brief.get("quick") or []:
        if not group.get("items"):
            if "无可核实" not in (group.get("empty_note") or ""):
                errors.append(f"quick「{group.get('channel')}」无条目且未标注无可核实热点")
            continue
        for entry in group["items"]:
            if not entry.get("source_ids"):
                errors.append(f"quick「{group.get('channel')}」条目缺少 source_ids")
            _check_ids(entry.get("source_ids") or [], by_sid, f"quick:{group.get('channel')}", errors)
    return errors


def validate_macro(macro: dict[str, Any], by_sid: dict[str, Item]) -> list[str]:
    errors: list[str] = []
    if _count(macro.get("summary", "")) < 100:
        errors.append("macro.summary 少于 100 字")
    if len(macro.get("trends") or []) < 2:
        errors.append("macro.trends 少于 2 条")
    if len(macro.get("briefs") or []) < 3:
        errors.append("macro.briefs 少于 3 条")
    for b in macro.get("briefs") or []:
        if not b.get("source_ids"):
            errors.append(f"macro.briefs「{b.get('title')}」缺少 source_ids")
        _check_ids(b.get("source_ids") or [], by_sid, "macro.briefs", errors)
    return errors


# ---------------------------------------------------------------- 来源回填

def _resolver(by_sid: dict[str, Item]):
    def resolve(ids: list[str]) -> list[dict[str, str]]:
        out, seen = [], set()
        for sid in ids:
            item = by_sid.get(sid)
            if not item or item.url in seen:
                continue
            seen.add(item.url)
            out.append({"title": item.title, "url": item.url, "source": item.source})
        return out
    return resolve


def attach_sources(brief: dict[str, Any], by_sid: dict[str, Item]) -> dict[str, Any]:
    resolve = _resolver(by_sid)

    for feat in brief.get("features") or []:
        urls: set[str] = set()
        for bucket in ("evolution", "context"):
            for bullet in feat.get(bucket) or []:
                bullet["sources"] = resolve(bullet["source_ids"])
                urls.update(s["url"] for s in bullet["sources"])
        feat["sources"] = resolve([sid for sid, item in by_sid.items() if item.url in urls])
        feat["source_ids"] = [sid for sid, item in by_sid.items() if item.url in urls]

    macro = brief.get("macro") or {}
    for b in macro.get("briefs") or []:
        b["sources"] = resolve(b.get("source_ids") or [])

    opc = brief.get("opc") or {}
    opc["sources"] = resolve(opc.get("source_ids") or [])

    for group in brief.get("quick") or []:
        for entry in group.get("items") or []:
            entry["sources"] = resolve(entry.get("source_ids") or [])
    return brief


# ---------------------------------------------------------------- 叙述重复检测

def _ngrams(text: str, n: int = 5) -> set[str]:
    clean = re.sub(r"[^\w\u4e00-\u9fa5]", "", text or "")
    if len(clean) < n:
        return {clean} if clean else set()
    return {clean[i:i + n] for i in range(len(clean) - n + 1)}


def overlap_ratio(new_text: str, history_texts: list[str]) -> float:
    """与历史叙述的最大 5-gram 重合率，用来判断是否在复述旧内容。"""
    new_set = _ngrams(new_text)
    if not new_set:
        return 0.0
    best = 0.0
    for old in history_texts:
        old_set = _ngrams(old)
        if not old_set:
            continue
        best = max(best, len(new_set & old_set) / len(new_set))
    return best


def brief_plain_text(brief: dict[str, Any]) -> str:
    parts: list[str] = []
    for feat in brief.get("features") or []:
        parts.append(feat.get("title", ""))
        parts.append(feat.get("dek", ""))
        for bucket in ("evolution", "context"):
            parts.extend(b.get("text", "") for b in feat.get(bucket) or [])
    return "".join(parts)


# ---------------------------------------------------------------- 编排

def _retry_hint(error: Exception, previous: str) -> str:
    """按错误类型给出定向修补指令，而不是笼统地"重新输出"。"""
    msg = str(error)
    head = "上一版未通过校验。"
    if "低于" in msg and "字下限" in msg:
        body = (
            "问题：正文字数不足。请在保持事实不变的前提下扩写 evolution 与 context："
            "每条补足到 90-120 字，补充时间点、具体数字、对照数据或各方反应；"
            "不要用形容词和空泛评论凑字数，不要新增素材里没有的事实，不要压缩已有内容。"
        )
    elif "截断" in msg or "JSON 不完整" in msg:
        body = (
            "问题：输出被截断。请压缩表达：删掉重复修饰与铺垫，每篇正文控制在 550-650 字，"
            "但 schema 的字段一个都不能少。"
        )
    elif "缺少 source_ids" in msg or "未知来源编号" in msg:
        body = (
            "问题：事实句缺来源。每个 kind=fact 的 bullet 必须带 source_ids，"
            "编号只能取自素材列表里出现过的 sXXX；找不到来源的句子请改写为判断句并把 source_ids 留空。"
        )
    elif "重复" in msg or "复述" in msg:
        body = (
            "问题：与近几日已播内容重复。只保留过去 24 小时的新增事实（新数字、新表态、新动作），"
            "删掉背景复述，换一个更有信息增量的切入角度。"
        )
    else:
        body = f"问题：{msg}"
    tail = (
        "请直接输出修正后的完整 JSON，不要解释，不要 Markdown 代码块，"
        "字段结构与上一版保持一致，只改需要改的部分。"
    )
    return head + body + tail


def _run_part(name: str, prompt: str, normalize, validate, *,
              max_tokens: int = 6000, attempts: int = 3) -> tuple[dict[str, Any], dict[str, Any]]:
    base = _messages(prompt)
    messages = list(base)
    last_error: Exception | None = None
    for attempt in range(attempts):
        content = ""
        try:
            content, usage, _ = call_llm(
                messages, max_tokens=max_tokens, temperature=0.55 if attempt == 0 else 0.3)
            data = parse_json(content)
            brief, _hits = normalize(data)
            errors = validate(brief)
            if errors:
                raise BriefError("；".join(errors[:8]))
            brief["_usage"] = usage
            brief["_attempts"] = attempt + 1
            return brief, usage
        except Exception as exc:  # noqa: BLE001
            last_error = exc
            # 保留上一版原文，让模型在既有稿子上定向修补，避免从零重写再犯同样的错
            messages = list(base)
            if content:
                messages.append({"role": "assistant", "content": content})
            messages.append({"role": "user", "content": _retry_hint(exc, content)})
    raise BriefError(f"{name} 生成失败（重试 {attempts} 次）：{last_error}")


def generate(date_str: str, items: list[Item], github: list[GitHubProject],
             x_trends: list[str], youtube: list[Item],
             history_prompt: str, history_texts: list[str]) -> tuple[dict[str, Any], dict[str, Any]]:
    by_sid = {item.sid: item for item in items + youtube if item.sid}
    common = {
        "DATE": date_str,
        "HISTORY": history_prompt or "（无历史记录）",
        "CANDIDATES": _build_candidates(items),
        "GITHUB": _build_github(github),
        "X_TRENDS": "、".join(x_trends) if x_trends else "（未抓取到）",
        "YOUTUBE": _build_youtube(youtube),
    }

    part_a, usage_a = _run_part(
        "主打报道",
        _fill(_read_prompt("part_a.md"), common),
        normalize_a,
        lambda b: validate_a(b, by_sid),
    )

    ratio = overlap_ratio(brief_plain_text(part_a), history_texts)
    if ratio > 0.45:
        retry = _fill(_read_prompt("part_a.md"), common) + (
            f"\n\n# 六、上一版与近 14 日已播叙述重复率 {ratio:.0%}，判定为复述旧内容。"
            f"请只写过去 24 小时的新增事实，删除与历史重复的背景与判断。\n"
        )
        part_a, usage_a = _run_part(
            "主打报道（去重重写）", retry, normalize_a,
            lambda b: validate_a(b, by_sid), attempts=2,
        )

    part_b, usage_b = _run_part(
        "宏观与案例",
        _fill(_read_prompt("part_b.md"), common),
        normalize_b,
        lambda b: validate_b(b, by_sid, github),
    )

    brief = {**part_a, **part_b}
    brief = attach_sources(brief, by_sid)
    brief["_usage"] = {
        "prompt_tokens": (usage_a.get("prompt_tokens", 0) + usage_b.get("prompt_tokens", 0)),
        "completion_tokens": (usage_a.get("completion_tokens", 0) + usage_b.get("completion_tokens", 0)),
    }
    brief["_attempts"] = {"part_a": part_a.get("_attempts"), "part_b": part_b.get("_attempts")}
    brief["_overlap"] = round(ratio, 3)
    return brief, brief["_usage"]


def refresh_macro(date_str: str, items: list[Item], previous_macro: dict[str, Any],
                  history_prompt: str) -> tuple[dict[str, Any], dict[str, Any]]:
    by_sid = {item.sid: item for item in items if item.sid}
    prompt = _fill(_read_prompt("macro_refresh.md"), {
        "DATE": date_str,
        "CANDIDATES": _build_candidates(items),
        "PREVIOUS_MACRO": json.dumps(previous_macro, ensure_ascii=False, indent=2),
        "HISTORY": history_prompt,
    })
    brief, usage = _run_part(
        "晨间宏观增量", prompt, normalize_macro_only,
        lambda b: validate_macro(b["macro"], by_sid),
    )
    macro = brief["macro"]
    for b in macro.get("briefs") or []:
        b["sources"] = _resolver(by_sid)(b.get("source_ids") or [])
    return macro, usage

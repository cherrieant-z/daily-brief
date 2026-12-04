# -*- coding: utf-8 -*-
"""大模型生成层：拼提示词、调用 DeepSeek、强校验、来源回填、失败重试。

关键约束：模型只能返回素材编号（source_ids），真实 URL 由本地映射回填，
从结构上杜绝"看起来很像"的编造链接。
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import httpx

from .config import CONFIG, TEMPLATES
from .fetch import GitHubProject, Item

PROMPT_PATH = Path(__file__).resolve().parent / "prompts" / "brief.md"

FORBIDDEN_PHRASES = [
    "小伙伴们", "大家好", "欢迎收听", "简单来说", "换句话说", "说白了",
    "让我们一起", "我们来看看", "今天聊聊", "干货", "小白", "一文读懂",
    "划重点", "总之", "总的来说", "话说回来", "值得注意的是", "不难发现",
    "众所周知", "首先我们",
]

QUICK_CHANNELS = ["OPC / 工业互联", "YouTube", "X", "TikTok"]


class BriefError(RuntimeError):
    pass


def _clean_field(text: Any) -> str:
    if not isinstance(text, str):
        return ""
    text = text.replace("**", "").replace("##", "").replace("`", "")
    text = re.sub(r"^\s*[-*•]\s+", "", text, flags=re.MULTILINE)
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"[ \t]+", " ", text)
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


def _as_list(value: Any) -> list[str]:
    if isinstance(value, list):
        return [_clean_field(v) for v in value if _clean_field(v)]
    if isinstance(value, str) and value.strip():
        return [_clean_field(value)]
    return []


def _build_candidates(items: list[Item]) -> str:
    return "\n".join(item.to_prompt_line() for item in items if item.channel != "youtube")


def _build_github(projects: list[GitHubProject]) -> str:
    if not projects:
        return "（今日未抓取到 GitHub Trending 数据，请将 github 字段写为空数组）"
    lines = []
    for p in projects:
        lines.append(
            f"{p.repo} | +{p.stars_today} stars today | {p.language or '未标注'} | "
            f"{p.description[:120]} | {p.url}"
        )
    return "\n".join(lines)


def _build_youtube(items: list[Item]) -> str:
    if not items:
        return "（未抓取到，简讯 YouTube 频道写「今日无可核实热点」）"
    return "\n".join(f"[{i.sid}] {i.title} | {i.url}" for i in items)


def build_messages(date_str: str, items: list[Item], github: list[GitHubProject],
                   x_trends: list[str], youtube: list[Item], history: str) -> list[dict[str, str]]:
    template = PROMPT_PATH.read_text(encoding="utf-8")
    prompt = (template
              .replace("{{DATE}}", date_str)
              .replace("{{HISTORY}}", history or "（无历史记录）")
              .replace("{{CANDIDATES}}", _build_candidates(items))
              .replace("{{GITHUB}}", _build_github(github))
              .replace("{{X_TRENDS}}", "、".join(x_trends) if x_trends else "（未抓取到）")
              .replace("{{YOUTUBE}}", _build_youtube(youtube)))
    return [
        {"role": "system", "content": "你是严谨的中文调查简报主编，只输出合法 JSON，不输出任何解释。"},
        {"role": "user", "content": prompt},
    ]


def call_llm(messages: list[dict[str, str]], temperature: float = 0.55) -> tuple[str, dict[str, Any]]:
    if not CONFIG.llm_api_key:
        raise BriefError("缺少 LLM_API_KEY，请在 .env 或 GitHub Secrets 中配置")
    url = f"{CONFIG.llm_base_url}/chat/completions"
    payload = {
        "model": CONFIG.llm_model,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": 8000,
        "response_format": {"type": "json_object"},
    }
    headers = {"Authorization": f"Bearer {CONFIG.llm_api_key}", "Content-Type": "application/json"}
    with httpx.Client(timeout=600) as client:
        resp = client.post(url, json=payload, headers=headers)
    if resp.status_code >= 400:
        raise BriefError(f"LLM 请求失败 {resp.status_code}: {resp.text[:400]}")
    data = resp.json()
    content = data["choices"][0]["message"]["content"]
    return content, data.get("usage", {})


def parse_json(content: str) -> dict[str, Any]:
    text = content.strip()
    text = re.sub(r"^```(?:json)?\s*", "", text)
    text = re.sub(r"\s*```$", "", text)
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end == -1:
        raise BriefError("模型未返回 JSON")
    return json.loads(text[start:end + 1])


def normalize(brief: dict[str, Any]) -> dict[str, Any]:
    """字段清洗、别名归一、禁词剔除。"""
    hits: list[str] = []

    def clean(value: Any) -> str:
        text, h = _strip_forbidden(_clean_field(value))
        hits.extend(h)
        return text

    quote = brief.get("quote") or {}
    brief["quote"] = {"text": clean(quote.get("text")), "note": clean(quote.get("note"))}

    features = []
    for feat in brief.get("features") or []:
        field = str(feat.get("field", "")).strip()
        if "人工智能" in field or field.upper() == "AI":
            field = "AI"
        elif "经济" in field:
            field = "国际经济"
        features.append({
            "field": field,
            "title": clean(feat.get("title")),
            "dek": clean(feat.get("dek")),
            "evolution": [clean(x) for x in _as_list(feat.get("evolution"))],
            "context": [clean(x) for x in _as_list(feat.get("context"))],
            "source_ids": [str(x) for x in (feat.get("source_ids") or [])],
        })
    brief["features"] = features

    macro = brief.get("macro") or {}
    brief["macro"] = {
        "summary": clean(macro.get("summary")),
        "trends": [{"label": clean(t.get("label")), "text": clean(t.get("text"))}
                   for t in (macro.get("trends") or []) if isinstance(t, dict)],
        "briefs": [{"title": clean(b.get("title")), "text": clean(b.get("text")),
                    "source_ids": [str(x) for x in (b.get("source_ids") or [])]}
                   for b in (macro.get("briefs") or []) if isinstance(b, dict)],
    }

    opc = brief.get("opc") or {}
    brief["opc"] = {
        "name": clean(opc.get("name")),
        "one_liner": clean(opc.get("one_liner")),
        "acquisition": clean(opc.get("acquisition")),
        "delivery": clean(opc.get("delivery")),
        "monetization": clean(opc.get("monetization")),
        "reusable": [clean(x) for x in _as_list(opc.get("reusable"))],
        "source_ids": [str(x) for x in (opc.get("source_ids") or [])],
    }

    gh = []
    for item in brief.get("github") or []:
        if not isinstance(item, dict):
            continue
        gh.append({
            "repo": str(item.get("repo", "")).strip(),
            "url": str(item.get("url", "")).strip(),
            "what": clean(item.get("what")),
            "tech": clean(item.get("tech")),
            "usecase": clean(item.get("usecase")),
        })
    brief["github"] = gh

    quick = []
    for group in brief.get("quick") or []:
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
        quick.append({
            "channel": channel,
            "items": [{"text": clean(i.get("text")),
                       "source_ids": [str(x) for x in (i.get("source_ids") or [])]}
                      for i in (group.get("items") or []) if isinstance(i, dict)],
        })
    brief["quick"] = quick

    brief["_forbidden_hits"] = sorted(set(hits))
    return brief


def _count(text: str) -> int:
    return len(re.sub(r"\s", "", text))


def validate(brief: dict[str, Any], by_sid: dict[str, Item], strict: bool = True) -> list[str]:
    errors: list[str] = []

    if _count(brief["quote"]["text"]) < 8:
        errors.append("quote.text 过短或为空")
    if _count(brief["quote"]["note"]) < 10:
        errors.append("quote.note 过短")

    features = brief.get("features") or []
    if len(features) != 2:
        errors.append(f"features 必须为 2 篇，当前 {len(features)} 篇")
    fields = {f.get("field") for f in features}
    if not {"AI", "国际经济"} <= fields:
        errors.append(f"features 必须覆盖 AI 与 国际经济，当前 {fields}")

    for feat in features:
        name = feat.get("title") or feat.get("field")
        if not feat.get("title"):
            errors.append(f"{name}: 缺少 title")
        if len(feat.get("evolution") or []) < 2:
            errors.append(f"{name}: evolution 少于 2 条")
        if len(feat.get("context") or []) < 2:
            errors.append(f"{name}: context 少于 2 条")
        if not feat.get("source_ids"):
            errors.append(f"{name}: 缺少 source_ids")
        for sid in feat.get("source_ids") or []:
            if sid not in by_sid:
                errors.append(f"{name}: 未知来源编号 {sid}")
        if strict:
            total = _count(feat.get("dek", "")) + sum(_count(x) for x in feat["evolution"]) \
                + sum(_count(x) for x in feat["context"])
            if total < 500:
                errors.append(f"{name}: 正文仅 {total} 字，低于 500 字下限")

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
        for sid in b.get("source_ids") or []:
            if sid not in by_sid:
                errors.append(f"macro.briefs: 未知来源编号 {sid}")

    opc = brief.get("opc") or {}
    for key in ("name", "acquisition", "delivery", "monetization"):
        if _count(opc.get(key, "")) < (2 if key == "name" else 50):
            errors.append(f"opc.{key} 内容不足")
    if len(opc.get("reusable") or []) < 2:
        errors.append("opc.reusable 少于 2 条")
    if not opc.get("source_ids"):
        errors.append("opc 缺少 source_ids")
    for sid in opc.get("source_ids") or []:
        if sid not in by_sid:
            errors.append(f"opc: 未知来源编号 {sid}")

    gh = brief.get("github") or []
    if not 2 <= len(gh) <= 3:
        errors.append(f"github 需 2-3 个项目，当前 {len(gh)}")
    for item in gh:
        if not item.get("url", "").startswith("https://github.com/"):
            errors.append(f"github「{item.get('repo')}」url 非法")
        if not item.get("what"):
            errors.append(f"github「{item.get('repo')}」缺少 what")

    channels = [g.get("channel") for g in brief.get("quick") or []]
    for expected in QUICK_CHANNELS:
        if expected not in channels:
            errors.append(f"quick 缺少频道 {expected}")
    for group in brief.get("quick") or []:
        if not group.get("items"):
            errors.append(f"quick「{group.get('channel')}」无条目")
        for entry in group.get("items") or []:
            for sid in entry.get("source_ids") or []:
                if sid not in by_sid:
                    errors.append(f"quick: 未知来源编号 {sid}")

    return errors


def attach_sources(brief: dict[str, Any], by_sid: dict[str, Item]) -> dict[str, Any]:
    """把 source_ids 映射为真实来源对象；未知编号丢弃。"""
    def resolve(ids: list[str]) -> list[dict[str, str]]:
        out, seen = [], set()
        for sid in ids:
            item = by_sid.get(sid)
            if not item or item.url in seen:
                continue
            seen.add(item.url)
            out.append({"title": item.title, "url": item.url, "source": item.source})
        return out

    for feat in brief["features"]:
        feat["sources"] = resolve(feat["source_ids"])
    for b in brief["macro"]["briefs"]:
        b["sources"] = resolve(b["source_ids"])
    brief["opc"]["sources"] = resolve(brief["opc"]["source_ids"])
    for group in brief["quick"]:
        for entry in group["items"]:
            entry["sources"] = resolve(entry["source_ids"])
    return brief


def generate(date_str: str, items: list[Item], github: list[GitHubProject],
             x_trends: list[str], youtube: list[Item], history: str) -> tuple[dict[str, Any], dict[str, Any]]:
    by_sid = {item.sid: item for item in items + youtube if item.sid}
    messages = build_messages(date_str, items, github, x_trends, youtube, history)

    last_error: Exception | None = None
    for attempt in range(3):
        try:
            content, usage = call_llm(messages, temperature=0.55 if attempt == 0 else 0.35)
            brief = normalize(parse_json(content))
            errors = validate(brief, by_sid, strict=(attempt < 2))
            if errors:
                raise BriefError("；".join(errors[:8]))
            brief = attach_sources(brief, by_sid)
            brief["_usage"] = usage
            brief["_attempts"] = attempt + 1
            return brief, usage
        except Exception as exc:  # noqa: BLE001
            last_error = exc
            messages = messages[:2] + [{
                "role": "user",
                "content": f"上一版未通过校验，问题：{exc}。请严格按 schema 重新输出完整 JSON，"
                           f"补足字数与来源编号，不要解释。",
            }]
    raise BriefError(f"生成失败（重试 3 次）：{last_error}")

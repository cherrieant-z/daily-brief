# -*- coding: utf-8 -*-
"""语音合成：Markdown 清洗 → 听觉适配 → edge-tts → 时长探测。

听觉适配只做四件事，不改写内容、不改判断：
1. 括号改逗号：书面语里「（前值 3.2%）」这种插入语，朗读时听不出层级；
2. 拆长句：超过 40 字不断句，一口气读完听不清主谓；
3. 数字补量词：把 % / x / 区间符号转成中文读法，避免念成符号；
4. 英文缩写首次附中文：AI、LLM、API 这类词第一次出现时给出中文全称。
网页正文保持原样，这套适配只作用于音频文本。
"""
from __future__ import annotations

import asyncio
import re
from pathlib import Path

import edge_tts
from mutagen.mp3 import MP3

# 缩写 → 中文全称。按长度倒序匹配，避免 API 被 AI 抢先替换。
ABBREVIATIONS: dict[str, str] = {
    "CAGR": "复合年增长率",
    "FOMC": "美联储公开市场委员会",
    "MES": "制造执行系统",
    "ERP": "企业资源计划",
    "LLM": "大语言模型",
    "RAG": "检索增强生成",
    "MCP": "模型上下文协议",
    "TAM": "可服务市场总额",
    "CAC": "获客成本",
    "LTV": "客户终身价值",
    "ARR": "年度经常性收入",
    "MRR": "月度经常性收入",
    "GMV": "商品交易总额",
    "SKU": "最小库存单位",
    "SOP": "标准作业程序",
    "OPC": "一人公司",
    "API": "应用程序接口",
    "GPU": "图形处理器",
    "CPU": "中央处理器",
    "TPU": "张量处理器",
    "SaaS": "软件即服务",
    "PaaS": "平台即服务",
    "IaaS": "基础设施即服务",
    "AGI": "通用人工智能",
    "TTS": "语音合成",
    "ASR": "语音识别",
    "IoT": "物联网",
    "IPO": "首次公开募股",
    "GDP": "国内生产总值",
    "CPI": "消费者价格指数",
    "PPI": "生产者价格指数",
    "ROI": "投资回报率",
    "PMF": "产品市场契合",
    "DAU": "日活跃用户",
    "MAU": "月活跃用户",
    "B2B": "企业对企业",
    "B2C": "企业对消费者",
    "SMB": "中小企业",
    "YC": "Y Combinator",
    "AI": "人工智能",
}

_UNIT_MAP = [
    (r"℃", "摄氏度"),
    (r"㎡", "平方米"),
    (r"\bkm\b", "公里"),
    (r"\bkg\b", "公斤"),
]


def clean_for_tts(text: str) -> str:
    """把 Markdown/HTML 噪音清干净，确保朗读时不会念出符号或网址。"""
    text = re.sub(r"```.*?```", "", text, flags=re.DOTALL)
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", text)
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"<[^>]+>", "", text)
    text = re.sub(r"https?://\S+", "", text)
    text = re.sub(r"^\s{0,3}#{1,6}\s*", "", text, flags=re.MULTILINE)
    text = re.sub(r"^\s{0,3}>\s?", "", text, flags=re.MULTILINE)
    text = re.sub(r"^\s{0,3}[-*+•]\s+", "", text, flags=re.MULTILINE)
    text = re.sub(r"^\s*[-—–]{3,}\s*$", "", text, flags=re.MULTILINE)
    text = text.replace("**", "").replace("__", "").replace("`", "")
    text = re.sub(r"(?<!\w)[*_](?!\w)", "", text)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    text = re.sub(r"（来源[:：][^）]*）", "", text)
    text = re.sub(r"\(来源[:：][^)]*\)", "", text)
    text = re.sub(r"[【】〔〕]", "", text)
    text = re.sub(r"[—–]{1,}", "，", text)
    return text.strip()


def _parens_to_commas(text: str) -> str:
    """规则 1：括号内容改为逗号插入语。"""
    prev = None
    while prev != text:
        prev = text
        text = re.sub(r"（([^（）]{1,80})）", r"，\1，", text)
        text = re.sub(r"\(([^()]{1,80})\)", r"，\1，", text)
    # 合并因替换产生的重复标点
    text = re.sub(r"[，,]{2,}", "，", text)
    text = re.sub(r"。\s*，", "。", text)
    text = re.sub(r"，\s*。", "。", text)
    text = re.sub(r"：\s*，", "：", text)
    text = re.sub(r"，([！？；：])", r"\1", text)
    text = re.sub(r"^[，、；：]+", "", text, flags=re.MULTILINE)
    return text


def _split_long_sentences(text: str, limit: int = 40) -> str:
    """规则 2：超过 40 字的句子在逗号/分号处断开。"""
    out: list[str] = []
    for raw in re.split(r"(?<=[。！？])", text):
        sentence = raw.strip()
        if not sentence:
            continue
        out.append(_split_one(sentence, limit))
    return "".join(out)


def _split_one(sentence: str, limit: int, depth: int = 0) -> str:
    """递归在逗号处断开，直到每段都不超过 limit 或无法再断。"""
    if len(sentence) <= limit or depth >= 3:
        return sentence
    cut = _best_cut(sentence, limit)
    if cut is None:
        return sentence
    head = sentence[:cut] + "。"
    tail = sentence[cut + 1:]
    return _split_one(head, limit, depth + 1) + _split_one(tail, limit, depth + 1)


# 断句安全阀：这些词开头的分句不能单独成句，否则会出现「。却还在等」「。成为首要条件」这类残句
CONTINUATIONS = (
    "却", "而", "并", "且", "则", "故", "或", "乃", "仍", "也", "都", "就", "才", "便",
    "再", "又", "还", "因", "由", "使", "令", "让", "被", "将", "把", "于", "以", "及",
    "至", "更", "成", "是", "为", "均", "皆", "共", "兼", "反", "进", "从而", "进而",
)
# 可以自然另起一句的开头
STARTERS = (
    "这", "那", "其", "该", "此", "目前", "当前", "同时", "此外", "另外", "不过", "因此",
    "所以", "然而", "但", "其中", "双方", "两者", "短期", "长期", "后续", "若", "如果",
    "一旦", "随着", "由于", "截至", "预计", "据", "今年", "去年", "明年", "上半年",
    "下半年", "同期", "同比", "环比", "一方面", "另一方面", "在", "对", "从", "需求",
    "供给", "成本", "价格", "市场", "政策", "企业", "投资", "消费", "出口", "进口",
)


def _best_cut(sentence: str, limit: int) -> int | None:
    """在句子中找一个安全的断句点：分号优先，逗号需满足后续分句可独立成句。"""
    low, high = int(limit * 0.3), int(len(sentence) * 0.85)
    best, best_score = None, 1e9
    for idx, char in enumerate(sentence):
        if char not in "，；、":
            continue
        if not low <= idx <= high:
            continue
        tail = sentence[idx + 1:].lstrip()
        if not tail:
            continue
        if tail.startswith(CONTINUATIONS):
            continue
        if char != "；" and not tail.startswith(STARTERS):
            continue
        score = abs(idx - len(sentence) * 0.55) - (6 if char == "；" else 0)
        if score < best_score:
            best, best_score = idx, score
    if best is None:
        return None
    if best < 10 or len(sentence) - best < 10:
        return None
    return best


def _numbers_to_speech(text: str) -> str:
    """规则 3：数字与符号补中文量词。"""
    text = re.sub(r"(\d+(?:\.\d+)?)\s*%", r"百分之\1", text)
    text = re.sub(r"(\d+(?:\.\d+)?)\s*[xX×]\s*", r"\1 倍 ", text)
    text = re.sub(r"Q([1-4])", lambda m: f"第{m.group(1)}季度", text)
    text = text.replace("H1", "上半年").replace("H2", "下半年")
    text = re.sub(r"(\d{1,2})\s*[-~～]\s*(\d{1,2})\s*(月|日|年)", r"\1 至 \2 \3", text)
    text = re.sub(r"\+(\d)", r"增加\1", text)
    for pattern, replacement in _UNIT_MAP:
        text = re.sub(pattern, replacement, text)
    text = re.sub(r"(\d)\s*个?基点", r"\1 个基点", text)
    return text


def _expand_abbreviations(text: str) -> str:
    """规则 4：缩写首次出现时补中文，只补一次。"""
    for abbr in sorted(ABBREVIATIONS, key=len, reverse=True):
        gloss = ABBREVIATIONS[abbr]
        pattern = re.compile(rf"(?<![A-Za-z0-9]){re.escape(abbr)}(?![A-Za-z0-9])")
        match = pattern.search(text)
        if not match:
            continue
        tail = text[match.end(): match.end() + len(gloss) + 3]
        if gloss in tail:
            continue
        text = text[:match.end()] + f"，即{gloss}" + text[match.end():]
    return text


def adapt_for_ear(text: str) -> str:
    """四项听觉适配，顺序不可颠倒：先去括号，再补量词与缩写，最后拆长句。"""
    text = _parens_to_commas(text)
    text = _numbers_to_speech(text)
    text = _expand_abbreviations(text)
    text = _split_long_sentences(text)
    text = re.sub(r"[ \t]{2,}", " ", text)
    text = re.sub(r"，{2,}", "，", text)
    # 中文之间的空格朗读时会变成停顿，去掉
    text = re.sub(r"(?<=[\u4e00-\u9fa5])\s+(?=[\u4e00-\u9fa5])", "", text)
    text = re.sub(r"^[，、；：\s]+", "", text, flags=re.MULTILINE)
    return text.strip()


async def _synth_once(text: str, out_path: Path, voice: str, rate: str) -> None:
    communicate = edge_tts.Communicate(text, voice, rate=rate)
    await communicate.save(str(out_path))


async def synthesize(text: str, out_path: Path, voice: str, rate: str = "+0%") -> dict[str, float | int]:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    cleaned = adapt_for_ear(clean_for_tts(text))
    if len(cleaned) < 50:
        raise RuntimeError("待合成文本过短，疑似清洗异常")

    last_error: Exception | None = None
    for attempt in range(3):
        try:
            await _synth_once(cleaned, out_path, voice, rate)
            if out_path.exists() and out_path.stat().st_size > 10_000:
                break
            raise RuntimeError("音频文件为空")
        except Exception as exc:  # noqa: BLE001
            last_error = exc
            await asyncio.sleep(3 * (attempt + 1))
    else:
        raise RuntimeError(f"edge-tts 合成失败：{last_error}")

    audio = MP3(out_path)
    duration = float(audio.info.length)
    return {
        "duration": round(duration, 1),
        "size": out_path.stat().st_size,
        "chars": len(cleaned),
    }

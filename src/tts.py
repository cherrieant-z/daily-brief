# -*- coding: utf-8 -*-
"""语音合成：Markdown 清洗 → edge-tts → 时长探测。"""
from __future__ import annotations

import asyncio
import re
from pathlib import Path

import edge_tts
from mutagen.mp3 import MP3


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
    return text.strip()


async def _synth_once(text: str, out_path: Path, voice: str, rate: str) -> None:
    communicate = edge_tts.Communicate(text, voice, rate=rate)
    await communicate.save(str(out_path))


async def synthesize(text: str, out_path: Path, voice: str, rate: str = "+0%") -> dict[str, float | int]:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    cleaned = clean_for_tts(text)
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

# -*- coding: utf-8 -*-
"""离线自检：不调用任何 API，验证归一化、校验、来源回填与叙述去重。

运行：python -m tests.test_pipeline
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from src import llm, render
from src.fetch import GitHubProject, Item


def make_items() -> list[Item]:
    now = datetime.now(timezone.utc)
    return [
        Item(title=f"素材{i}", url=f"https://example.com/{i}", source="样例",
             published=now, summary="摘要", channel="ai", sid=f"s{i:03d}")
        for i in range(1, 9)
    ]


def test_part_a() -> None:
    payload = {
        "quote": {"text": "增长不来自更多的机会，而来自更少的犹豫。",
                  "note": "机会成本最高的时刻，是已经知道该做什么却还在等信号的时候。"},
        "features": [
            {
                "field": "人工智能", "tier": "main", "title": "模型厂商下调推理价格",
                "dek": "三家厂商在同一窗口下调推理接口价格。",
                "evolution": [
                    {"text": "两家厂商下调长上下文报价，降幅约四成。", "kind": "fact", "source_ids": ["s001"]},
                    {"text": "批处理队列开放，单位成本降至三分之一。", "kind": "fact", "source_ids": ["s002"]},
                    {"text": "开发者关注接口兼容性。", "kind": "fact", "source_ids": ["s003"]},
                ],
                "context": [
                    {"text": "应用层毛利结构被改写。", "kind": "fact", "source_ids": ["s004"]},
                    {"text": "议价权转向工程效率与生态锁定。", "kind": "judgment", "source_ids": []},
                ],
            },
            {
                "field": "国际经济", "tier": "secondary", "title": "运价指数连续回落",
                "dek": "即期运价环比下降 6.4%。",
                "evolution": [
                    {"text": "运价连续第三周走低。", "kind": "fact", "source_ids": ["s005"]},
                    {"text": "船公司未大规模停航。", "kind": "fact", "source_ids": ["s006"]},
                    {"text": "欧洲航线降幅最大。", "kind": "fact", "source_ids": ["s005"]},
                ],
                "context": [{"text": "对进口依赖度高的品类构成成本利好。", "kind": "judgment", "source_ids": []},
                            {"text": "若补库需求不回升，盈利预期面临下修。", "kind": "judgment", "source_ids": []}],
                "downgrade_note": "今日无同等量级事件",
            },
        ],
    }
    brief, hits = llm.normalize_a(payload)
    by_sid = {i.sid: i for i in make_items()}
    errors = llm.validate_a(brief, by_sid)
    # 字数不足是有意为之（样例文本短），其余结构问题必须为零
    structural = [e for e in errors if "字" not in e]
    assert not structural, structural
    assert brief["features"][0]["field"] == "AI"
    assert brief["features"][1]["tier"] == "secondary"
    assert brief["features"][1]["context"][0]["kind"] == "judgment"

    brief = llm.attach_sources(brief, by_sid)
    feat = brief["features"][0]
    assert feat["evolution"][0]["sources"][0]["url"] == "https://example.com/1"
    assert feat["context"][1]["sources"] == []
    print("part_a ok")


def test_part_b() -> None:
    github = [GitHubProject(repo="example/agent", url="https://github.com/example/agent",
                            description="运行时", language="Python", stars_today=100, stars_total="1k"),
              GitHubProject(repo="example/sheet", url="https://github.com/example/sheet",
                            description="表格解析", language="Go", stars_today=80, stars_total="2k")]
    payload = {
        "macro": {
            "summary": "国内流动性平稳，海外降息预期收敛。" * 6,
            "trends": [{"label": "流动性", "text": "短端资金面偏松。"},
                       {"label": "降息预期", "text": "概率回落至 48%。"}],
            "briefs": [{"title": "央行净投放", "text": "三日累计 4200 亿元。", "source_ids": ["s001"]},
                       {"title": "专项债提速", "text": "完成额度 92%。", "source_ids": ["s002"]},
                       {"title": "美债走陡", "text": "十年期上行 7 个基点。", "source_ids": ["s003"]}],
        },
        "opc": {"name": "单人数据订阅", "one_liner": "一个人维护行业数据库。",
                "acquisition": "靠公开指数换流量。" * 8, "delivery": "看板加月度简报。" * 8,
                "monetization": "年订阅 4800 元。" * 8,
                "reusable": ["先公开再卖完整版", "交付标准化"], "source_ids": ["s004"]},
        "github": [{"repo": "example/agent", "url": "https://github.com/example/agent",
                    "what": "代理运行时", "tech": "单进程调度", "usecase": "内部自动化"},
                   {"repo": "example/sheet", "url": "https://github.com/example/sheet",
                    "what": "表格解析", "tech": "规则引擎", "usecase": "对账清洗"}],
        "quick": [
            {"channel": "OPC / 工业互联", "items": [{"text": "某厂商开放设备接口。", "source_ids": ["s005"]}]},
            {"channel": "YouTube", "items": [], "empty_note": "今日无可核实热点"},
            {"channel": "X", "items": [{"text": "开发者反馈排队延迟。", "source_ids": ["s006"]}]},
            {"channel": "TikTok", "items": [], "empty_note": "今日无可核实热点"},
        ],
    }
    brief, _ = llm.normalize_b(payload)
    by_sid = {i.sid: i for i in make_items()}
    errors = llm.validate_b(brief, by_sid, github)
    assert not errors, errors
    brief = llm.attach_sources(brief, by_sid)
    assert brief["macro"]["briefs"][0]["sources"][0]["url"] == "https://example.com/1"
    print("part_b ok")


def test_guards() -> None:
    github = [GitHubProject(repo="example/agent", url="https://github.com/example/agent",
                            description="", language="", stars_today=0, stars_total="")]
    bad = {
        "macro": {"summary": "短", "trends": [], "briefs": [{"title": "x", "text": "y", "source_ids": []}]},
        "opc": {"name": "", "acquisition": "", "delivery": "", "monetization": "",
                "reusable": [], "source_ids": []},
        "github": [{"repo": "example/agent", "url": "https://github.com/fake/repo",
                    "what": "", "tech": "", "usecase": ""}],
        "quick": [{"channel": "YouTube", "items": [], "empty_note": ""}],
    }
    brief, _ = llm.normalize_b(bad)
    errors = llm.validate_b(brief, {}, github)
    joined = "；".join(errors)
    assert "url 与 Trending 数据不一致" in joined, joined
    assert "缺少频道" in joined
    assert "无条目且未标注" in joined
    print("guards ok")


def test_overlap() -> None:
    old = "推理价格下行改写应用层毛利结构，长文本与多轮代理类产品重新具备可行性。"
    same = llm.overlap_ratio(old, [old])
    diff = llm.overlap_ratio("航运运价连续三周回落，欧洲航线降幅最大，补库需求弱于往年。", [old])
    assert same > 0.9 and diff < 0.1, (same, diff)
    print("overlap ok")


def test_render() -> None:
    fixture = json.loads((Path(__file__).parent / "fixture.json").read_text(encoding="utf-8"))
    brief = render.upgrade_brief(fixture)
    record = {"date": "2026-12-04", "brief": brief,
              "audio": {"url": "audio/brief-2026-12-04.mp3", "duration": 420, "size": 1, "chars": 1}}
    text = render.build_tts_text(record)
    assert "本刊判断" in text
    assert "本篇为次要报道" in text
    assert "http" not in text
    print("render ok")


if __name__ == "__main__":
    test_part_a()
    test_part_b()
    test_guards()
    test_overlap()
    test_render()
    print("全部通过")
